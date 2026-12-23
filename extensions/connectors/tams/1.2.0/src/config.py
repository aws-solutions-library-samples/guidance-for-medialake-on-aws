"""The connector's settings, read from ``CONNECTOR_CONFIG``.

The connectors service validates the settings against this version's template and puts
them in the worker's environment as ``CONNECTOR_CONFIG`` (JSON keyed by the declared
names), at provisioning and again whenever they change. The checks below repeat the
template's rules, so the worker never runs on settings the template would refuse.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: The template's bounds on ``completeAfterSeconds``: one minute to one week.
COMPLETE_AFTER_SECONDS = (60, 604800)
DEFAULT_COMPLETE_AFTER_SECONDS = 3600
#: ``ingestMode``: how new media is found. ``poll`` is the default (and every earlier
#: connector's mode after an upgrade).
POLL = "poll"
WEBHOOK = "webhook"
INGEST_MODES = (POLL, WEBHOOK)
#: The template's bounds on ``pollIntervalMinutes`` (one minute to a day) and
#: ``reconcileIntervalMinutes`` (one minute to an hour).
POLL_INTERVAL_MINUTES = (1, 1440)
DEFAULT_POLL_INTERVAL_MINUTES = 1
RECONCILE_INTERVAL_MINUTES = (1, 60)
DEFAULT_RECONCILE_INTERVAL_MINUTES = 5
#: The template's bounds on ``renditionRefreshMinutes`` (five minutes to a day). Unset
#: means :data:`WEBHOOK_RENDITION_REFRESH_MINUTES` in webhook mode and
#::data:`POLL_RENDITION_REFRESH_MINUTES` when polling.
RENDITION_REFRESH_MINUTES = (5, 1440)
WEBHOOK_RENDITION_REFRESH_MINUTES = 60
POLL_RENDITION_REFRESH_MINUTES = 10
#: ``storeClock``: how the store stamps media time. ``tai`` is the TAMS standard (TAI
#: seconds from the Unix epoch, 37 s ahead of UTC); ``utc`` is a store that stamps Unix
#: time. The media clock kinds they declare (``shared_utilities.live_sources.clock``).
STORE_CLOCK_TAI = "tai"
STORE_CLOCK_UTC = "utc"
CLOCK_KINDS = {STORE_CLOCK_TAI: "epoch_tai", STORE_CLOCK_UTC: "epoch_utc"}
#: The template's bounds on ``clockOffsetSeconds``: a day either way.
CLOCK_OFFSET_SECONDS = (-86400, 86400)


class ConfigError(ValueError):
    """The connector's settings cannot drive the worker."""


@dataclass(frozen=True)
class Settings:
    integration_id: str
    #: Quiet period after the store's newest ``segments_updated`` that completes a source.
    complete_after_seconds: int = DEFAULT_COMPLETE_AFTER_SECONDS
    #: ``createDerivedAssetSources``: the Default TAMS Pipeline gives each new derived
    #: asset its own Source and Flows in the store. The worker only stamps
    #: ``write_since`` while it is on (1.0.0 writes nothing to the store for it).
    create_derived_asset_sources: bool = False
    #: ``writeIntegrationId``: the integration whose credential may write to the store.
    #: The worker uses it for the store webhook only (:mod:`write_access`).
    write_integration_id: str | None = None
    #: ``ingestMode``: what the administrator asked for. Whether the worker runs in
    #: webhook mode is its own rule (:func:`webhook.webhook_mode`), never this alone.
    ingest_mode: str = POLL
    #: ``pollIntervalMinutes``: the tick's interval in poll mode.
    poll_interval_minutes: int = DEFAULT_POLL_INTERVAL_MINUTES
    #: ``reconcileIntervalMinutes``: the safety sweep's interval in webhook mode.
    reconcile_interval_minutes: int = DEFAULT_RECONCILE_INTERVAL_MINUTES
    #: ``renditionRefreshMinutes``: how often each source's renditions are read again when
    #: nothing announced a change; ``None`` for the mode's default
    #: (:func:`effective_rendition_refresh_minutes`).
    rendition_refresh_minutes: int | None = None
    #: ``storeClock``: ``tai`` or ``utc``.
    store_clock: str = STORE_CLOCK_TAI
    #: ``clockOffsetSeconds``: seconds added to the store's stamps to reach air time.
    clock_offset_seconds: float = 0.0

    @property
    def clock_kind(self) -> str:
        """The media clock kind the store's stamps are in (``epoch_tai`` | ``epoch_utc``)."""
        return CLOCK_KINDS[self.store_clock]


def effective_rendition_refresh_minutes(settings: Settings, webhook: bool) -> int:
    """The setting, else 60 minutes in webhook mode and 10 when polling."""
    if settings.rendition_refresh_minutes is not None:
        return settings.rendition_refresh_minutes
    return WEBHOOK_RENDITION_REFRESH_MINUTES if webhook else POLL_RENDITION_REFRESH_MINUTES


def load_settings(raw_json: str | None) -> Settings:
    """Parse ``CONNECTOR_CONFIG``; raise :class:`ConfigError` when it is absent or unusable."""
    if not raw_json:
        raise ConfigError("CONNECTOR_CONFIG is not set")
    try:
        raw = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ConfigError("CONNECTOR_CONFIG is not JSON") from exc
    if not isinstance(raw, Mapping):
        raise ConfigError("CONNECTOR_CONFIG is not a JSON object")
    return settings_from(raw)


def _whole(raw: Mapping[str, Any], name: str, default: int, bounds: tuple[int, int]) -> int:
    value = raw.get(name)
    if value is None:
        return default
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not float(value).is_integer()
    ):
        raise ConfigError(f"{name} must be a whole number")
    low, high = bounds
    if not low <= int(value) <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return int(value)


def settings_from(raw: Mapping[str, Any]) -> Settings:
    integration_id = raw.get("integrationId")
    if not isinstance(integration_id, str) or not integration_id.strip():
        raise ConfigError("integrationId is required")
    value = raw.get("completeAfterSeconds")
    if value is None:
        complete_after = DEFAULT_COMPLETE_AFTER_SECONDS
    elif (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not float(value).is_integer()
    ):
        raise ConfigError("completeAfterSeconds must be a whole number")
    else:
        complete_after = int(value)
    low, high = COMPLETE_AFTER_SECONDS
    if not low <= complete_after <= high:
        raise ConfigError(f"completeAfterSeconds must be between {low} and {high}")
    create = raw.get("createDerivedAssetSources", False)
    if not isinstance(create, bool):
        raise ConfigError("createDerivedAssetSources must be true or false")
    write_integration = raw.get("writeIntegrationId")
    if write_integration is not None and not isinstance(write_integration, str):
        raise ConfigError("writeIntegrationId must be an integration id")
    mode = raw.get("ingestMode", POLL)
    if mode not in INGEST_MODES:
        raise ConfigError("ingestMode must be poll or webhook")
    store_clock = raw.get("storeClock", STORE_CLOCK_TAI)
    if store_clock not in CLOCK_KINDS:
        raise ConfigError("storeClock must be tai or utc")
    offset = raw.get("clockOffsetSeconds", 0)
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        raise ConfigError("clockOffsetSeconds must be a number")
    low, high = CLOCK_OFFSET_SECONDS
    if not low <= offset <= high:
        raise ConfigError(f"clockOffsetSeconds must be between {low} and {high}")
    return Settings(
        integration_id=integration_id.strip(),
        complete_after_seconds=complete_after,
        create_derived_asset_sources=create,
        write_integration_id=(write_integration or "").strip() or None,
        ingest_mode=mode,
        poll_interval_minutes=_whole(
            raw, "pollIntervalMinutes", DEFAULT_POLL_INTERVAL_MINUTES, POLL_INTERVAL_MINUTES
        ),
        reconcile_interval_minutes=_whole(
            raw,
            "reconcileIntervalMinutes",
            DEFAULT_RECONCILE_INTERVAL_MINUTES,
            RECONCILE_INTERVAL_MINUTES,
        ),
        rendition_refresh_minutes=(
            None
            if raw.get("renditionRefreshMinutes") is None
            else _whole(raw, "renditionRefreshMinutes", 0, RENDITION_REFRESH_MINUTES)
        ),
        store_clock=store_clock,
        clock_offset_seconds=float(offset),
    )
