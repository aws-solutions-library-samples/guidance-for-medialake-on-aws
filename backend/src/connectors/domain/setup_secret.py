"""What a ``setup`` type's worker answers to the ``setup_secret`` action (design A.10).

The worker makes a NEW setup key, stores it in the connector's key secret and answers it
once::

    {"name": "<the name it was given>", "value": "<the new key>", "previousValidUntil": <epoch s>}

The platform reads the answer here and refuses any other shape, so a worker that answers
something else fails visibly instead of showing a person a wrong key. ``previousValidUntil``
is the time the key that was in use before keeps working until; on the wire it is ISO 8601
UTC with a ``Z``.

The value is a secret. :class:`SetupSecret` keeps it out of its ``repr`` and every error
here names a rule, never the value.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "MAX_VALUE_CHARS",
    "MIN_VALUE_CHARS",
    "SetupSecret",
    "SetupSecretInvalid",
    "parse_setup_secret",
]

MIN_VALUE_CHARS = 16
MAX_VALUE_CHARS = 256
#: 9999-12-31T23:59:59Z: the last second ISO 8601 four-digit years can show.
_MAX_EPOCH_SECONDS = 253_402_300_799
_ANSWER_KEYS = frozenset({"name", "value", "previousValidUntil"})


class SetupSecretInvalid(ValueError):
    """A ``setup_secret`` answer in a shape the platform refuses. The message never holds the value."""


@dataclass(frozen=True)
class SetupSecret:
    """A parsed answer. ``value`` is left out of ``repr`` so it cannot reach a log by accident."""

    name: str
    value: str = field(repr=False)
    previous_valid_until: int

    def previous_valid_until_iso(self) -> str:
        """``previous_valid_until`` as ISO 8601 UTC with a ``Z``, to the second."""
        moment = datetime.fromtimestamp(self.previous_valid_until, tz=UTC)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def as_wire(self) -> dict[str, str]:
        return {
            "name": self.name,
            "value": self.value,
            "previousValidUntil": self.previous_valid_until_iso(),
        }


def parse_setup_secret(payload: Any, *, expected_name: str) -> SetupSecret:
    """The worker's answer, validated, or :class:`SetupSecretInvalid`.

    The answer must name the secret that was asked for: a worker that answers another
    name is refused rather than shown under the wrong step.
    """
    if not isinstance(payload, Mapping):
        raise SetupSecretInvalid("the answer must be an object")
    if set(payload) != _ANSWER_KEYS:
        raise SetupSecretInvalid(
            "the answer must have exactly the keys name, value and previousValidUntil"
        )
    name = payload["name"]
    if not isinstance(name, str) or name != expected_name:
        raise SetupSecretInvalid("name must be the name that was asked for")
    value = payload["value"]
    if not isinstance(value, str) or not MIN_VALUE_CHARS <= len(value) <= MAX_VALUE_CHARS:
        raise SetupSecretInvalid(
            f"value must be text of {MIN_VALUE_CHARS} to {MAX_VALUE_CHARS} characters"
        )
    until = payload["previousValidUntil"]
    if isinstance(until, bool) or not isinstance(until, int) or not 0 < until <= _MAX_EPOCH_SECONDS:
        raise SetupSecretInvalid("previousValidUntil must be a whole number of epoch seconds")
    return SetupSecret(name=name, value=value, previous_valid_until=until)
