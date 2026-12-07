"""The tenant face switch.

``GET /entities/settings/faces``  the stored switch and what it means here
``PUT /entities/settings/faces``  set it

The same shape as the voiceprint switch (``routes/voice_settings.py``): ``faces`` is
``off`` (default), ``hour_only`` or ``persistent``; ``faceRetentionDays`` optionally bounds
how long an enrolled face lives; ``faceClusterUnboundRetentionDays`` how long an unbound
global face lives unseen; ``identityReviewTeamId`` is the team identity review items are
assigned to (voice, face and name items alike; format-checked only, because team
membership is owned by Teams and Reviews).

The deployment flags stay the outer gate. ``GET`` reports ``effective``: the stored switch
narrowed by ``faces.enabled`` and ``faces.enrollment_enabled``. Leaving ``persistent``
publishes ``FacePurgeRequested`` BEFORE the new value is stored, and the erasure worker
deletes the tenant's enrolled faces.

:func:`require_face_mode` is the one server-side check every face route that recognises
or stores a face calls after its deployment-flag checks, so a stale node read can never
widen the mode and a tenant left at ``off`` is neither recognised nor enrolled.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import FacePurgeRequested
from domain.face_settings import (
    FACES_OFF,
    FaceSettingsError,
    effective_face_mode,
    mode_allows,
    needs_face_purge,
    stored_face_mode,
    validate_face_settings,
    validate_review_team_id,
)
from handler import app, logger, tracer
from infra.identity_repository import IdentityRepository
from pydantic import Field, StrictInt

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import DependencyUnavailableError, MediaLakeError
from shared_utilities.identity_features import (
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    feature_enabled,
)
from shared_utilities.models import BaseRequest

_identity = IdentityRepository()


class FaceModeRefusedError(MediaLakeError):
    """409: the tenant's effective face mode does not allow this face operation.

    ``FACES_OFF`` when the tenant is ``off``, ``FACES_NOT_PERSISTENT`` when it is above
    ``off`` but below what the route needs. Every node treats both as a skip.
    """

    def __init__(self, effective: str, minimum: str) -> None:
        code = "FACES_OFF" if effective == FACES_OFF else "FACES_NOT_PERSISTENT"
        super().__init__(
            f"the tenant's face switch is '{effective}', and this operation needs "
            f"'{minimum}' [{code}]",
            error_code=code,
            status_code=409,
        )


class FaceSettingsRequest(BaseRequest):
    """Body for ``PUT /entities/settings/faces`` (camelCase on the wire)."""

    faces: str = Field(min_length=1, max_length=32)
    # StrictInt so JSON `true` or "14" is refused rather than coerced to a day count.
    face_retention_days: StrictInt | None = None
    face_cluster_unbound_retention_days: StrictInt | None = None
    identity_review_team_id: str | None = Field(default=None, max_length=64)


def _flags() -> tuple[bool, bool]:
    return feature_enabled(ENV_FACES_ENABLED), feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)


def effective_mode_for(tenant_id: str) -> str:
    """The tenant's effective face mode (stored switch narrowed by the deployment flags)."""
    faces_enabled, enrollment_enabled = _flags()
    row = _identity.get_face_settings(tenant_id) or {}
    return effective_face_mode(
        stored_face_mode(row),
        faces_enabled=faces_enabled,
        enrollment_enabled=enrollment_enabled,
    )


def require_face_mode(ctx: Any, minimum: str) -> str:
    """Refuse with 409 unless the tenant's effective face mode is at least *minimum*.

    Called after a route's own deployment-flag checks (which keep their 404/400), on
    every face route that recognises or stores a face. Returns the effective mode.
    """
    effective = effective_mode_for(ctx.tenant_id)
    if not mode_allows(effective, minimum):
        logger.info(
            "Face operation refused by the tenant face switch",
            extra={"tenant_id": ctx.tenant_id, "effective": effective, "minimum": minimum},
        )
        raise FaceModeRefusedError(effective, minimum)
    return effective


def _view(row: dict[str, Any] | None) -> dict[str, Any]:
    faces_enabled, enrollment_enabled = _flags()
    stored = stored_face_mode(row)
    retention = (row or {}).get("face_retention_days")
    clusters = (row or {}).get("face_cluster_unbound_retention_days")
    return {
        "faces": stored,
        "faceRetentionDays": int(retention) if retention is not None else None,
        "faceClusterUnboundRetentionDays": int(clusters) if clusters is not None else None,
        "identityReviewTeamId": (row or {}).get("identity_review_team_id") or None,
        "effective": effective_face_mode(
            stored, faces_enabled=faces_enabled, enrollment_enabled=enrollment_enabled
        ),
        "facesEnabled": faces_enabled,
        "enrollmentEnabled": enrollment_enabled,
        "updatedAt": (row or {}).get("updated_at"),
        "updatedBy": (row or {}).get("updated_by"),
    }


class _FaceSettingsBadRequest(MediaLakeError):
    """400 with the domain's code and the field it names."""

    def __init__(self, exc: FaceSettingsError) -> None:
        super().__init__(
            str(exc),
            error_code=exc.code,
            status_code=400,
            field=exc.field or None,
        )


@app.get("/entities/settings/faces")
@tracer.capture_method
def get_face_settings():
    """The tenant's face switch, retention, review team and the effective mode."""
    ctx = get_current_context()
    return json_response(_view(_identity.get_face_settings(ctx.tenant_id)))


@app.put("/entities/settings/faces")
@tracer.capture_method
def put_face_settings():
    """Set the switch. Leaving ``persistent`` starts the tenant's face purge."""
    ctx = get_current_context()
    req = parse_request_body(app, FaceSettingsRequest)
    faces_enabled, enrollment_enabled = _flags()
    try:
        faces, retention, cluster_retention = validate_face_settings(
            req.faces,
            req.face_retention_days,
            req.face_cluster_unbound_retention_days,
            faces_enabled=faces_enabled,
            enrollment_enabled=enrollment_enabled,
        )
        team_id = validate_review_team_id(req.identity_review_team_id)
    except FaceSettingsError as exc:
        if exc.code == "BAD_REQUEST":
            raise BadRequestError(str(exc)) from exc
        raise _FaceSettingsBadRequest(exc) from exc

    previous = _identity.get_face_settings(ctx.tenant_id) or {}
    if needs_face_purge(previous.get("faces"), faces):
        # Published BEFORE the switch is stored, so a failed publish stores nothing and
        # the retry still sees `persistent` and publishes again (voice_settings' order).
        event_id = publish_event(
            FacePurgeRequested(
                tenant_id=ctx.tenant_id,
                requested_by=ctx.user_id or "",
                requested_at=datetime.now(UTC).isoformat(),
            )
        )
        if event_id is None:
            raise DependencyUnavailableError(
                "event bus",
                "the face purge request could not be published; nothing was changed, "
                "retry the request",
            )
        logger.info(
            "Faces leave persistent; tenant face purge requested",
            extra={"tenant_id": ctx.tenant_id, "faces": faces},
        )
    row = _identity.put_face_settings(
        ctx.tenant_id,
        faces=faces,
        retention_days=retention,
        cluster_retention_days=cluster_retention,
        identity_review_team_id=team_id,
        updated_by=ctx.user_id or "",
    )
    return json_response(_view(row))
