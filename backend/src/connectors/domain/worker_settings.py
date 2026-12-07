"""A connector's settings: where they live on its record, and how they reach its worker.

The settings are the record's ``config`` (:func:`config_of`), stored verbatim under
the names the connector type declares.

A connector's validated settings (its ``config``) are given
to its worker as one environment variable, ``CONNECTOR_CONFIG``, at provisioning and
again on every change and upgrade. The environment is the one path that reaches
every worker, including those deployed into another account, which cannot read the
primary connectors table.

Lambda caps a function's environment at 4096 bytes, measured as its variables object
in compact JSON — names, values, quotes, commas and braces. The platform's own
variables take about 600 bytes of it for an S3 worker, so settings are refused above
:data:`MAX_SETTINGS_BYTES`, weighed as they sit in the environment — at validation,
where the person can still fix them, rather than when Lambda refuses the function. The
whole environment is checked again (:func:`check_environment`) wherever it is written,
so a deployment whose own variables run long is refused in words rather than by Lambda.

Settings are not secrets: credentials stay in integrations.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from .declaration import ConfigInvalid

__all__ = [
    "CONFIG_VARIABLE",
    "DEPLOYMENT_NAME_VARIABLE",
    "MAX_ENVIRONMENT_BYTES",
    "MAX_SETTINGS_BYTES",
    "RETIRED_VARIABLES",
    "check_deliverable",
    "check_environment",
    "config_of",
    "encode_settings",
    "environment_bytes",
    "environment_with_settings",
]

#: The worker's settings, as compact JSON.
CONFIG_VARIABLE = "CONNECTOR_CONFIG"

#: This Media Lake deployment's identifier, ``{resource_prefix}-{environment}``: what a
#: worker tags the things it creates in a shared remote system with.
DEPLOYMENT_NAME_VARIABLE = "DEPLOYMENT_NAME"

#: The most a worker can be given once encoded (Lambda's 4 KB environment, less the
#: platform's own variables and headroom).
MAX_SETTINGS_BYTES = 3000

#: Lambda's cap on a function's environment: its variables object as compact JSON
#: (names, values, quotes, commas, braces), in UTF-8. Lambda troubleshooting guide,
#: "InvalidParameterValueException … exceeded the 4KB limit".
MAX_ENVIRONMENT_BYTES = 4096

#: Variables that carried settings before the declared model. Removed whenever the
#: settings are pushed, so a worker's environment holds one copy of its settings.
RETIRED_VARIABLES = ("PREFIX_FILTER", "DEDUP_CONFIG", "QUOTA_CHECK_FALLBACK")


def config_of(record: Mapping[str, Any] | None) -> dict[str, Any]:
    """A connector record's settings as stored (``{}`` for a record without any)."""
    config = (record or {}).get("config")
    return dict(config) if isinstance(config, Mapping) else {}


def encode_settings(config: Mapping[str, Any]) -> str:
    """The settings as the worker receives them: compact, key-sorted JSON."""
    return json.dumps(dict(config), separators=(",", ":"), sort_keys=True, default=_number)


def _serialized_bytes(value: Any) -> int:
    """UTF-8 bytes of ``value`` as compact JSON — how Lambda measures an environment."""
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def check_deliverable(config: Mapping[str, Any]) -> None:
    """Refuse settings too large for a worker's environment.

    Weighed as they sit in the environment: one JSON string, so every quote in the
    settings costs an escape as well.
    """
    size = _serialized_bytes(encode_settings(config)) - 2  # the string's own quotes
    if size > MAX_SETTINGS_BYTES:
        raise ConfigInvalid(
            [
                {
                    "path": "",
                    "message": (
                        f"the settings are {size} bytes once encoded; a connector's worker "
                        f"can be given at most {MAX_SETTINGS_BYTES}"
                    ),
                }
            ]
        )


def environment_with_settings(
    variables: Mapping[str, str] | None, config: Mapping[str, Any]
) -> dict[str, str]:
    """A worker's environment with ``CONNECTOR_CONFIG`` set and retired settings removed."""
    env = {k: v for k, v in dict(variables or {}).items() if k not in RETIRED_VARIABLES}
    env[CONFIG_VARIABLE] = encode_settings(config)
    return env


def environment_bytes(variables: Mapping[str, str]) -> int:
    """What an environment weighs against Lambda's cap: its variables object as compact
    JSON in UTF-8 — names, values, quotes, commas and braces, as Lambda measures it."""
    return _serialized_bytes({str(k): str(v) for k, v in variables.items()})


def check_environment(variables: Mapping[str, str]) -> None:
    """Refuse an environment Lambda would refuse, before it is written."""
    size = environment_bytes(variables)
    if size > MAX_ENVIRONMENT_BYTES:
        settings = _serialized_bytes(str(variables.get(CONFIG_VARIABLE, ""))) - 2
        raise ConfigInvalid(
            [
                {
                    "path": "",
                    "message": (
                        f"the worker's environment would be {size} bytes ({settings} of "
                        f"them settings); Lambda allows at most {MAX_ENVIRONMENT_BYTES}"
                    ),
                }
            ]
        )


def _number(value: Any) -> Any:
    """DynamoDB hands numbers back as ``Decimal``; the worker reads JSON numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")
