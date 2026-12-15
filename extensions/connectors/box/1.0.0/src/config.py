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

POLL = "poll"
WEBHOOK = "webhook"
KEEP = "keep"
TRASH = "trash"
FOLLOW = "follow"
OFF = "off"
DAILY = "daily"
WEEKLY = "weekly"

#: The template's bounds, repeated.
POLL_INTERVAL_MINUTES = (1, 1440)
RECONCILE_INTERVAL_MINUTES = (1, 60)
MAX_COPY_RUNS = (2, 100)
BOX_CALLS_PER_MINUTE = (10, 1000)
MAX_PATTERNS = 100


class ConfigError(ValueError):
    """The connector's settings cannot drive the worker."""


#: The report function's fixed concurrency cap (template.yaml resources.functions).
REPORT_RUNS = 2


@dataclass(frozen=True)
class Settings:
    integration_id: str
    destination_connector_id: str
    destination_prefix: str
    ingest_mode: str = POLL
    poll_interval_minutes: int = 1
    reconcile_interval_minutes: int = 5
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    on_source_delete: str = KEEP
    on_source_rename: str = FOLLOW
    full_sync_schedule: str = OFF
    max_copy_runs: int = 8
    box_calls_per_minute: int = 900
    deep_verify: bool = False

    @property
    def calls_per_container(self) -> int:
        """``box_calls_per_minute`` is one total for the connector. Every container that can
        run at once (up to ``max_copy_runs`` copy runs, :data:`REPORT_RUNS` report runs and
        the control worker) gets an equal share for its own limiter, so together they stay
        inside the total."""
        return max(1, self.box_calls_per_minute // (self.max_copy_runs + REPORT_RUNS + 1))

    @property
    def name_filter(self) -> dict[str, list[str]]:
        return {"include": list(self.include), "exclude": list(self.exclude)}


def load_settings(raw_json: str | None) -> Settings:
    """Parse ``CONNECTOR_CONFIG``; raise :class:`ConfigError` when it is absent or unusable."""
    if not raw_json:
        raise ConfigError("CONNECTOR_CONFIG is not set")
    try:
        raw = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        raise ConfigError("CONNECTOR_CONFIG is not JSON") from None
    if not isinstance(raw, Mapping):
        raise ConfigError("CONNECTOR_CONFIG is not a JSON object")
    return settings_from(raw)


def _text(raw: Mapping[str, Any], name: str) -> str:
    value = raw.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} is required")
    return value.strip()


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


def _choice(raw: Mapping[str, Any], name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = raw.get(name, default)
    if value is None:
        return default
    if value not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}")
    return str(value)


def _patterns(raw: Mapping[str, Any], name: str) -> tuple[str, ...]:
    value = raw.get(name)
    if value is None:
        return ()
    if (
        not isinstance(value, list)
        or len(value) > MAX_PATTERNS
        or not all(isinstance(item, str) for item in value)
    ):
        raise ConfigError(f"{name} must be a list of at most {MAX_PATTERNS} patterns")
    return tuple(value)


def settings_from(raw: Mapping[str, Any]) -> Settings:
    prefix = _text(raw, "destinationPrefix")
    if not prefix.endswith("/"):
        raise ConfigError("destinationPrefix must end with /")
    deep = raw.get("deepVerify", False)
    if not isinstance(deep, bool):
        raise ConfigError("deepVerify must be true or false")
    return Settings(
        integration_id=_text(raw, "integrationId"),
        destination_connector_id=_text(raw, "destinationConnectorId"),
        destination_prefix=prefix,
        ingest_mode=_choice(raw, "ingestMode", POLL, (POLL, WEBHOOK)),
        poll_interval_minutes=_whole(raw, "pollIntervalMinutes", 1, POLL_INTERVAL_MINUTES),
        reconcile_interval_minutes=_whole(
            raw, "reconcileIntervalMinutes", 5, RECONCILE_INTERVAL_MINUTES
        ),
        include=_patterns(raw, "include"),
        exclude=_patterns(raw, "exclude"),
        on_source_delete=_choice(raw, "onSourceDelete", KEEP, (KEEP, TRASH)),
        on_source_rename=_choice(raw, "onSourceRename", FOLLOW, (FOLLOW, "keep")),
        full_sync_schedule=_choice(raw, "fullSyncSchedule", OFF, (OFF, DAILY, WEEKLY)),
        max_copy_runs=_whole(raw, "maxCopyRuns", 8, MAX_COPY_RUNS),
        box_calls_per_minute=_whole(raw, "boxCallsPerMinute", 900, BOX_CALLS_PER_MINUTE),
        deep_verify=deep,
    )
