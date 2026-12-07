"""Event parameters — the facts a trigger copies from its event into the run.

A domain event announces a fact, and a pipeline it starts usually needs a few of the
event's fields: a ``MediaWindowReady`` names the window's asset, its source and the
range of media that is ready. The trigger node declares which, as ``param → detail
path`` on its node config (``NodeConfig.event_params``). The trigger worker copies
exactly those into the ``service-event`` envelope it synthesizes for the run, so nodes
read them like any trigger param (``{{nodes.<trigger>.output.params.<name>}}``). Nodes
still never see the raw event: what reaches them is what the pipeline declared, under
names the pipeline chose.

A path is dotted keys inside ``detail`` (``window_id``, ``range.start``).
A path the event lacks is absent from ``params`` — one pipeline may consume event
types that do not all carry every field, and absence is not an error. A value is the
event's JSON value (string, number, boolean, list or object), at most
:data:`MAX_VALUE_BYTES` serialised.

Limits: at most :data:`MAX_EVENT_PARAMS` names per pipeline, snake_case. A
declaration outside them is refused when the pipeline is saved (``PIPE_048``) and
again at deploy; a value outside them refuses the start (``EVENT_PARAM_VALUE_INVALID``)
rather than truncating it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

__all__ = [
    "MAX_EVENT_PARAMS",
    "MAX_VALUE_BYTES",
    "EventParamsError",
    "extract_event_params",
    "merge_event_params",
    "validate_event_params",
]

MAX_EVENT_PARAMS = 32
MAX_VALUE_BYTES = 8192
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,7}$")


class EventParamsError(ValueError):
    """An event-params declaration, or a value one run would copy, outside the limits.

    ``code`` is the typed error: ``EVENT_PARAMS_INVALID`` for a bad declaration,
    ``EVENT_PARAM_VALUE_INVALID`` for a value an event carried.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def validate_event_params(declaration: Mapping[str, Any] | None) -> dict[str, str]:
    """Validate one trigger's ``event_params``; return it normalised (paths stripped).

    Raises :class:`EventParamsError` (``EVENT_PARAMS_INVALID``).
    """
    if not declaration:
        return {}
    if not isinstance(declaration, Mapping):
        raise EventParamsError("EVENT_PARAMS_INVALID", "event_params must be an object")
    if len(declaration) > MAX_EVENT_PARAMS:
        raise EventParamsError(
            "EVENT_PARAMS_INVALID",
            f"at most {MAX_EVENT_PARAMS} event params per trigger (got {len(declaration)})",
        )
    out: dict[str, str] = {}
    for name, path in declaration.items():
        if not isinstance(name, str) or not _NAME.match(name):
            raise EventParamsError(
                "EVENT_PARAMS_INVALID", f"event param names are snake_case identifiers: {name!r}"
            )
        if not isinstance(path, str) or not _PATH.match(path.strip()):
            raise EventParamsError(
                "EVENT_PARAMS_INVALID",
                f"event param {name!r}: a path is dotted keys inside the event detail "
                f"(e.g. 'window_start', 'derivation.timerange'), got {path!r}",
            )
        out[name] = path.strip()
    return out


def merge_event_params(
    declarations: Iterable[tuple[str, Mapping[str, Any] | None]],
) -> dict[str, str]:
    """A pipeline's declaration: the union of its trigger nodes' declarations.

    ``declarations`` is ``(trigger alias, declaration)`` pairs. A
    pipeline has one trigger worker and an EventBridge delivery does not say which
    rule matched, so every trigger's declaration applies to every run; a name two
    triggers read from different paths would mean two things and is refused, as is a
    union over :data:`MAX_EVENT_PARAMS`.
    """
    merged: dict[str, str] = {}
    declared_by: dict[str, str] = {}
    for label, declaration in declarations:
        for name, path in validate_event_params(declaration).items():
            if name in merged and merged[name] != path:
                raise EventParamsError(
                    "EVENT_PARAMS_INVALID",
                    f"event param {name!r} reads {merged[name]!r} on trigger "
                    f"{declared_by[name]!r} but {path!r} on trigger {label!r}; every "
                    "trigger of a pipeline must read a name from the same path",
                )
            merged[name] = path
            declared_by.setdefault(name, label)
    if len(merged) > MAX_EVENT_PARAMS:
        raise EventParamsError(
            "EVENT_PARAMS_INVALID",
            f"at most {MAX_EVENT_PARAMS} event params per pipeline across its triggers "
            f"(got {len(merged)})",
        )
    return merged


_MISSING = object()


def _lookup(detail: Mapping[str, Any], path: str) -> Any:
    value: Any = detail
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return _MISSING
        value = value[part]
    return value


def extract_event_params(
    declaration: Mapping[str, str] | None, detail: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Copy the declared fields of one event's ``detail``; absent paths are skipped.

    Raises :class:`EventParamsError` (``EVENT_PARAM_VALUE_INVALID``) for a value that
    is not JSON or serialises to more than :data:`MAX_VALUE_BYTES`.
    """
    params: dict[str, Any] = {}
    if not declaration or not isinstance(detail, Mapping):
        return params
    for name, path in declaration.items():
        value = _lookup(detail, path)
        if value is _MISSING:
            continue
        try:
            size = len(json.dumps(value, separators=(",", ":")).encode())
        except (TypeError, ValueError) as exc:
            raise EventParamsError(
                "EVENT_PARAM_VALUE_INVALID", f"event param {name!r} ({path}) is not JSON"
            ) from exc
        if size > MAX_VALUE_BYTES:
            raise EventParamsError(
                "EVENT_PARAM_VALUE_INVALID",
                f"event param {name!r} ({path}) is {size} bytes; at most {MAX_VALUE_BYTES}",
            )
        params[name] = value
    return params
