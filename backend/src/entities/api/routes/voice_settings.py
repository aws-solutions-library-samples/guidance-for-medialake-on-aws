"""The tenant voiceprint switch.

``GET /entities/settings/voiceprints``  the stored switch and what it means here
``PUT /entities/settings/voiceprints``  set it

There was no per-tenant identity settings surface (face recognition is gated per
deployment and per pipeline), so the switch lives with the evidence it governs, in
the entities domain. ``identity.voiceprints`` is ``off`` (default), ``hour_only`` or
``persistent``; ``identity.voiceprintRetentionDays`` optionally bounds how long a
stored voiceprint lives, and ``identity.voiceClusterUnboundRetentionDays`` (default 30)
how long an unbound voice cluster of the registry lives unheard.

``persistent`` needs the deployment flag ``VOICES_ENROLLMENT_ENABLED`` and is refused
by name while it is off. ``GET`` reports ``effective``: the mode a pipeline must apply,
the stored switch narrowed by the flag. Leaving ``persistent`` publishes
``VoiceprintPurgeRequested``, and the erasure worker deletes every stored voiceprint
of the tenant, because "off" must mean that nothing is kept.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import VoiceprintPurgeRequested
from domain.voice_evidence import (
    VOICEPRINTS_OFF,
    VoiceSettingsError,
    effective_mode,
    needs_purge,
    validate_cluster_retention,
    validate_settings,
)
from handler import app, logger, tracer
from infra.identity_repository import IdentityRepository
from pydantic import Field, StrictInt

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import DependencyUnavailableError
from shared_utilities.identity_features import ENV_VOICES_ENROLLMENT_ENABLED, feature_enabled
from shared_utilities.models import BaseRequest

_identity = IdentityRepository()


class VoiceSettingsRequest(BaseRequest):
    """Body for ``PUT /entities/settings/voiceprints`` (camelCase on the wire)."""

    voiceprints: str = Field(min_length=1, max_length=32)
    # StrictInt so JSON `true` or "14" reaches the domain validators as what it is
    # and is refused, rather than coerced to a day count first.
    voiceprint_retention_days: StrictInt | None = None
    #: How long an unbound voice cluster of the registry lives unheard.
    voice_cluster_unbound_retention_days: StrictInt | None = None


def _view(row: dict[str, Any] | None) -> dict[str, Any]:
    enrollment = feature_enabled(ENV_VOICES_ENROLLMENT_ENABLED)
    stored = str((row or {}).get("voiceprints") or VOICEPRINTS_OFF)
    retention = (row or {}).get("voiceprint_retention_days")
    clusters = (row or {}).get("voice_cluster_unbound_retention_days")
    return {
        "voiceprints": stored,
        "voiceprintRetentionDays": int(retention) if retention is not None else None,
        "voiceClusterUnboundRetentionDays": int(clusters) if clusters is not None else None,
        "effective": effective_mode(stored, enrollment_enabled=enrollment),
        "enrollmentEnabled": enrollment,
        "updatedAt": (row or {}).get("updated_at"),
        "updatedBy": (row or {}).get("updated_by"),
    }


@app.get("/entities/settings/voiceprints")
@tracer.capture_method
def get_voice_settings():
    """The tenant's voiceprint switch, retention and the effective mode."""
    ctx = get_current_context()
    return json_response(_view(_identity.get_voice_settings(ctx.tenant_id)))


@app.put("/entities/settings/voiceprints")
@tracer.capture_method
def put_voice_settings():
    """Set the switch. Leaving ``persistent`` starts the tenant's voiceprint purge."""
    ctx = get_current_context()
    req = parse_request_body(app, VoiceSettingsRequest)
    try:
        voiceprints, retention = validate_settings(
            req.voiceprints,
            req.voiceprint_retention_days,
            enrollment_enabled=feature_enabled(ENV_VOICES_ENROLLMENT_ENABLED),
        )
        cluster_retention = validate_cluster_retention(req.voice_cluster_unbound_retention_days)
    except VoiceSettingsError as exc:
        raise BadRequestError(str(exc)) from exc

    previous = _identity.get_voice_settings(ctx.tenant_id) or {}
    if needs_purge(previous.get("voiceprints"), voiceprints):
        # Published BEFORE the switch is stored, so a failed publish stores nothing
        # and the retry still sees `persistent` and publishes again. The other order
        # would store "off" and lose the purge: an "off" that keeps every voiceprint.
        event_id = publish_event(
            VoiceprintPurgeRequested(tenant_id=ctx.tenant_id, requested_by=ctx.user_id or "")
        )
        if event_id is None:
            raise DependencyUnavailableError(
                "event bus",
                "the voiceprint purge request could not be published; nothing was "
                "changed, retry the request",
            )
        logger.info(
            "Voiceprints leave persistent; tenant purge requested",
            extra={"tenant_id": ctx.tenant_id, "voiceprints": voiceprints},
        )
    row = _identity.put_voice_settings(
        ctx.tenant_id,
        voiceprints=voiceprints,
        retention_days=retention,
        cluster_retention_days=cluster_retention,
        updated_by=ctx.user_id or "",
    )
    return json_response(_view(row))
