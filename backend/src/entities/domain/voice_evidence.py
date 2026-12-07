"""Stored voiceprints as person evidence — the pure rules.

A voiceprint is stored only for an hour speaker that name evidence bound to a person,
and every stored vector is reachable from a ``voice`` evidence row (pointer
``vector_index_id`` + ``vector_key``). That is what makes deletion complete: the
entities domain owns the rows, so it owns the rules for the vectors behind them.

* **The tenant switch** ``identity.voiceprints``: ``off`` (default), ``hour_only``
  (centroids inside one hour, nothing persisted) or ``persistent``. ``persistent``
  also needs the deployment flag ``VOICES_ENROLLMENT_ENABLED``, and the switch can
  only narrow what the flag allows.
* **The cap.** A person keeps at most :data:`VOICEPRINT_CAP` stored voiceprints; an
  attach beyond it detaches the oldest bindings (and deletes their vectors), so a
  voice model follows the person's recent recordings.
* **Retention.** ``identity.voiceprintRetentionDays`` (default none) bounds how long
  a binding lives; the daily sweep detaches older ones.

Kept pure (no clock, no I/O) for the same reason ``evidence.py`` is.

"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final

__all__ = [
    "MAX_RETENTION_DAYS",
    "VOICEPRINT_CAP",
    "VOICEPRINT_MODES",
    "VOICEPRINTS_OFF",
    "VOICEPRINTS_HOUR_ONLY",
    "VOICEPRINTS_PERSISTENT",
    "VoiceSettingsError",
    "effective_mode",
    "expired_rows",
    "needs_purge",
    "over_cap_rows",
    "validate_cluster_retention",
    "validate_settings",
]

VOICEPRINTS_OFF: Final[str] = "off"
VOICEPRINTS_HOUR_ONLY: Final[str] = "hour_only"
VOICEPRINTS_PERSISTENT: Final[str] = "persistent"

#: Ordered from least to most retained. The order is what "narrow" means.
VOICEPRINT_MODES: Final[tuple[str, ...]] = (
    VOICEPRINTS_OFF,
    VOICEPRINTS_HOUR_ONLY,
    VOICEPRINTS_PERSISTENT,
)

#: Stored voiceprints per person. The oldest binding beyond it is detached.
VOICEPRINT_CAP: Final[int] = 20

#: Longest retention a tenant may set. A bound rather than a policy: a value past it
#: is almost certainly a unit mistake (hours or seconds typed as days).
MAX_RETENTION_DAYS: Final[int] = 3650


class VoiceSettingsError(ValueError):
    """A tenant voiceprint setting the domain refuses; the route maps it to 400."""


def validate_settings(
    voiceprints: str, retention_days: Any, *, enrollment_enabled: bool
) -> tuple[str, int | None]:
    """Validate a requested ``(voiceprints, voiceprintRetentionDays)`` pair.

    ``persistent`` is refused while the deployment does not enable voice enrollment,
    by name, rather than stored and silently narrowed: an administrator who asked for
    persistence must learn it is unavailable.
    """
    if voiceprints not in VOICEPRINT_MODES:
        raise VoiceSettingsError(
            f"voiceprints must be one of {list(VOICEPRINT_MODES)}, got {voiceprints!r}"
        )
    if voiceprints == VOICEPRINTS_PERSISTENT and not enrollment_enabled:
        raise VoiceSettingsError(
            "voiceprints 'persistent' needs voice enrollment, which this deployment "
            "does not enable (faces.voice_enrollment_enabled). [EVIDENCE_VOICE_GATED]"
        )
    if retention_days is None:
        return voiceprints, None
    if isinstance(retention_days, bool) or not isinstance(retention_days, int):
        raise VoiceSettingsError("voiceprintRetentionDays must be a whole number of days")
    if not 1 <= retention_days <= MAX_RETENTION_DAYS:
        raise VoiceSettingsError(
            f"voiceprintRetentionDays must be between 1 and {MAX_RETENTION_DAYS}"
        )
    return voiceprints, retention_days


#: Bounds of ``identity.voiceClusterUnboundRetentionDays``: how long an
#: unbound voice cluster of the registry lives without being heard. Default 30.
CLUSTER_RETENTION_DAYS_RANGE: Final[tuple[int, int]] = (1, 365)


def validate_cluster_retention(days: Any) -> int | None:
    """Validate ``voiceClusterUnboundRetentionDays``: ``None`` (the default), or 1–365."""
    if days is None:
        return None
    low, high = CLUSTER_RETENTION_DAYS_RANGE
    if isinstance(days, bool) or not isinstance(days, int):
        raise VoiceSettingsError("voiceClusterUnboundRetentionDays must be a whole number of days")
    if not low <= days <= high:
        raise VoiceSettingsError(
            f"voiceClusterUnboundRetentionDays must be between {low} and {high}"
        )
    return days


def effective_mode(stored: str | None, *, enrollment_enabled: bool) -> str:
    """The mode a pipeline must apply: the stored switch, narrowed by the flag.

    An unset or unknown stored value is ``off``, the restrictive reading.
    """
    mode = stored if stored in VOICEPRINT_MODES else VOICEPRINTS_OFF
    if mode == VOICEPRINTS_PERSISTENT and not enrollment_enabled:
        return VOICEPRINTS_HOUR_ONLY
    return mode


def needs_purge(previous: str | None, requested: str) -> bool:
    """Whether a switch change must purge the tenant's stored voiceprints.

    Leaving ``persistent`` for anything else means nothing is to be kept, so what was
    kept is deleted. Moving between ``off`` and ``hour_only`` stores nothing either way.
    """
    return previous == VOICEPRINTS_PERSISTENT and requested != VOICEPRINTS_PERSISTENT


def _attached_at(row: dict[str, Any]) -> str:
    return str(row.get("attached_at") or "")


def over_cap_rows(rows: list[dict[str, Any]], cap: int = VOICEPRINT_CAP) -> list[dict[str, Any]]:
    """The active voice rows to detach so at most ``cap`` remain: the oldest first.

    Ties on ``attached_at`` break on the evidence key so the choice is deterministic.
    """
    active = [r for r in rows if r.get("status") == "active" and r.get("modality") == "voice"]
    if len(active) <= cap:
        return []
    ordered = sorted(active, key=lambda r: (_attached_at(r), str(r.get("evidence_key") or "")))
    return ordered[: len(active) - cap]


def expired_rows(
    rows: list[dict[str, Any]], *, retention_days: int, now: datetime
) -> list[dict[str, Any]]:
    """Active voice rows attached more than ``retention_days`` before ``now``.

    A row with no parseable ``attached_at`` is kept: deleting someone's evidence on a
    missing timestamp would be a silent loss, and the cap still bounds it.
    """
    cutoff = now - timedelta(days=retention_days)
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.get("status") != "active" or row.get("modality") != "voice":
            continue
        try:
            attached = datetime.fromisoformat(_attached_at(row).replace("Z", "+00:00"))
        except ValueError:
            continue
        if attached.tzinfo is None:
            continue
        if attached < cutoff:
            out.append(row)
    return out
