"""The tenant face switch.

``identity.faces`` is ``off`` (default), ``hour_only`` or ``persistent``, the same shape as
the voiceprint switch (:mod:`domain.voice_evidence`). The deployment flags stay the outer
gate: ``faces.enabled`` off makes every tenant ``off``, and ``faces.enrollment_enabled`` off
narrows ``persistent`` to ``hour_only``.

* ``off`` — no face is recognised or stored for the tenant by any path.
* ``hour_only`` — faces may be detected and grouped inside an hour or a run (registered
  transient collections), and nothing about a face outlives it.
* ``persistent`` — faces may be recognised against and enrolled into the tenant's DEFAULT
  index and the face-cluster registry.

Pure: no AWS imports.
"""

from __future__ import annotations

from typing import Any, Final

__all__ = [
    "CLUSTER_RETENTION_DAYS_RANGE",
    "FACES_HOUR_ONLY",
    "DEFAULT_FACE_MODE",
    "FACES_OFF",
    "FACES_PERSISTENT",
    "FACE_MODES",
    "FaceSettingsError",
    "MAX_FACE_RETENTION_DAYS",
    "effective_face_mode",
    "mode_allows",
    "needs_face_purge",
    "stored_face_mode",
    "validate_face_settings",
    "validate_review_team_id",
]

FACES_OFF: Final[str] = "off"
FACES_HOUR_ONLY: Final[str] = "hour_only"
FACES_PERSISTENT: Final[str] = "persistent"

#: Ordered from least to most retained. The order is what "narrow" and "at least" mean.
FACE_MODES: Final[tuple[str, ...]] = (FACES_OFF, FACES_HOUR_ONLY, FACES_PERSISTENT)

#: What a tenant that never stored the switch gets (faces are on by default; the
#: deployment flags remain the outer gate). An explicitly stored ``off`` stays off.
DEFAULT_FACE_MODE: Final[str] = FACES_PERSISTENT

#: Longest ``faceRetentionDays`` a tenant may set (a value past it is a unit mistake).
MAX_FACE_RETENTION_DAYS: Final[int] = 3650

#: Bounds of ``faceClusterUnboundRetentionDays``: how long an unbound global face lives
#: unseen. ``None`` means the default (30 days, applied by the sweeper).
CLUSTER_RETENTION_DAYS_RANGE: Final[tuple[int, int]] = (1, 365)

#: ``identityReviewTeamId``: format only. Team membership is owned by Teams and Reviews.
_TEAM_ID_CHARS: Final[frozenset[str]] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


class FaceSettingsError(ValueError):
    """A tenant face setting the domain refuses; the route maps it to 400 with ``code``."""

    def __init__(self, message: str, *, code: str = "BAD_REQUEST", field: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.field = field


def _days(value: Any, *, name: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise FaceSettingsError(f"{name} must be a whole number of days", field=name)
    if not low <= value <= high:
        raise FaceSettingsError(f"{name} must be between {low} and {high}", field=name)
    return value


def validate_review_team_id(value: Any) -> str | None:
    """``identityReviewTeamId``: ``None`` or ``^[A-Za-z0-9_-]{1,64}$``."""
    if value is None:
        return None
    text = str(value)
    if not 1 <= len(text) <= 64 or any(ch not in _TEAM_ID_CHARS for ch in text):
        raise FaceSettingsError(
            "identityReviewTeamId must be 1-64 characters of letters, digits, '_' or '-'",
            field="identityReviewTeamId",
        )
    return text


def validate_face_settings(
    mode: str,
    retention_days: Any,
    cluster_retention_days: Any,
    *,
    faces_enabled: bool,
    enrollment_enabled: bool,
) -> tuple[str, int | None, int | None]:
    """Validate a requested ``(faces, faceRetentionDays, faceClusterUnboundRetentionDays)``.

    Refused by name rather than stored and silently narrowed: an administrator who asked
    for a mode the deployment cannot provide must learn so.
    """
    if mode not in FACE_MODES:
        raise FaceSettingsError(
            f"faces must be one of {list(FACE_MODES)}, got {mode!r}", field="faces"
        )
    if mode != FACES_OFF and not faces_enabled:
        raise FaceSettingsError(
            f"faces '{mode}' needs face recognition, which this deployment does not "
            "enable (faces.enabled)",
            code="FACES_DISABLED",
            field="faces",
        )
    if mode == FACES_PERSISTENT and not enrollment_enabled:
        raise FaceSettingsError(
            "faces 'persistent' needs face enrollment, which this deployment does not "
            "enable (faces.enrollment_enabled)",
            code="FACES_PERSISTENT_UNAVAILABLE",
            field="faces",
        )
    retention = _days(retention_days, name="faceRetentionDays", low=1, high=MAX_FACE_RETENTION_DAYS)
    low, high = CLUSTER_RETENTION_DAYS_RANGE
    clusters = _days(
        cluster_retention_days, name="faceClusterUnboundRetentionDays", low=low, high=high
    )
    return mode, retention, clusters


def effective_face_mode(
    stored: str | None, *, faces_enabled: bool, enrollment_enabled: bool
) -> str:
    """The mode every face path must apply: the stored switch narrowed by the flags.

    | Stored | ``faces.enabled`` | ``faces.enrollment_enabled`` | Effective |
    |---|---|---|---|
    | any | false | any | ``off`` |
    | ``persistent`` | true | false | ``hour_only`` |
    | ``hour_only`` / ``persistent`` | true | true | as stored |
    | unset | true | true | ``persistent`` (:data:`DEFAULT_FACE_MODE`) |
    | unknown | any | any | ``off`` |
    """
    if not faces_enabled:
        return FACES_OFF
    mode = stored or DEFAULT_FACE_MODE
    if mode not in FACE_MODES:
        mode = FACES_OFF
    if mode == FACES_PERSISTENT and not enrollment_enabled:
        return FACES_HOUR_ONLY
    return mode


def stored_face_mode(row: dict[str, Any] | None) -> str:
    """The switch a tenant's settings row holds; no row, or no value, is the default."""
    return str((row or {}).get("faces") or DEFAULT_FACE_MODE)


def mode_allows(effective: str, minimum: str) -> bool:
    """Whether ``effective`` is at least ``minimum`` in :data:`FACE_MODES` order."""
    if effective not in FACE_MODES or minimum not in FACE_MODES:
        return False
    return FACE_MODES.index(effective) >= FACE_MODES.index(minimum)


def needs_face_purge(previous: str | None, requested: str) -> bool:
    """Leaving ``persistent`` deletes what was kept; ``off``/``hour_only`` keep nothing.

    An unset *previous* is the default, ``persistent``, so the first ``off`` also purges.
    """
    return (previous or DEFAULT_FACE_MODE) == FACES_PERSISTENT and requested != FACES_PERSISTENT
