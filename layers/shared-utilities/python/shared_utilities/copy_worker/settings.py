"""The settings every copying worker for an object store shares.

The connectors service validates a connector's settings against its version's template and
puts them in the worker's environment as ``CONNECTOR_CONFIG`` (JSON keyed by the declared
names). A provider reads its own names (its project, its account) and calls
:func:`common_settings` for the rest. The checks repeat the template's rules, so the worker
never runs on settings the template would refuse.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

KEEP = "keep"
TRASH = "trash"
OFF = "off"
DAILY = "daily"
WEEKLY = "weekly"

#: The template's bounds, repeated.
MAX_COPY_RUNS = (2, 100)
MAX_PATTERNS = 100


class ConfigError(ValueError):
    """The connector's settings cannot drive the worker."""


@dataclass(frozen=True)
class Settings:
    #: The bucket or container the connector copies from.
    source: str
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    on_source_delete: str = KEEP
    full_sync_schedule: str = DAILY
    max_copy_runs: int = 8
    deep_verify: bool = False

    @property
    def name_filter(self) -> dict[str, list[str]]:
        return {"include": list(self.include), "exclude": list(self.exclude)}


def parse_json(raw_json: str | None) -> Mapping[str, Any]:
    """The ``CONNECTOR_CONFIG`` object; :class:`ConfigError` when absent or unusable."""
    if not raw_json:
        raise ConfigError("CONNECTOR_CONFIG is not set")
    try:
        raw = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        raise ConfigError("CONNECTOR_CONFIG is not JSON") from None
    if not isinstance(raw, Mapping):
        raise ConfigError("CONNECTOR_CONFIG is not a JSON object")
    return raw


def text(raw: Mapping[str, Any], name: str) -> str:
    value = raw.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} is required")
    return value.strip()


def whole(raw: Mapping[str, Any], name: str, default: int, bounds: tuple[int, int]) -> int:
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


def choice(raw: Mapping[str, Any], name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = raw.get(name, default)
    if value is None:
        return default
    if value not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}")
    return str(value)


def patterns(raw: Mapping[str, Any], name: str) -> tuple[str, ...]:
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


def common_settings(raw: Mapping[str, Any], *, source: str) -> Settings:
    """The shared settings of a connector whose source bucket or container is ``source``."""
    deep = raw.get("deepVerify", False)
    if not isinstance(deep, bool):
        raise ConfigError("deepVerify must be true or false")
    return Settings(
        source=source,
        include=patterns(raw, "include"),
        exclude=patterns(raw, "exclude"),
        on_source_delete=choice(raw, "onSourceDelete", KEEP, (KEEP, TRASH)),
        full_sync_schedule=choice(raw, "fullSyncSchedule", DAILY, (OFF, DAILY, WEEKLY)),
        max_copy_runs=whole(raw, "maxCopyRuns", 8, MAX_COPY_RUNS),
        deep_verify=deep,
    )
