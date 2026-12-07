"""The pipeline-state group key (spec pipeline-state-live-entities).

A pipeline names the group its pipeline- and step-scope state is kept under with a
template over the run's normalized trigger output (the document
``_normalize_trigger_output`` builds in the trigger worker): literal text plus
``{{trigger.<path>}}`` references, where ``<path>`` is a dotted path from one of
``subject``, ``subjects``, ``params``, ``origin``, ``assetId`` or ``entityId``, with
``[n]`` list indexes. Examples::

    {{trigger.subject.assetId}}
    {{trigger.params.source_asset_id}}:{{trigger.params.window_ordinal}}

``groupKeyByOrigin[origin.kind]`` overrides ``groupKey`` for starts of that origin
kind, and ``null`` makes those starts groupless.

Resolution happens in the trigger worker before single flight and
``StartExecution`` (and in the deploy worker's test path, over ``test_payload``).
A reference that resolves to nothing, to a non-scalar, or to a value over 512
characters refuses the start: starting with an empty or default group would merge
unrelated subjects' state.

Pure and stdlib-only: the trigger worker ships it in its own small zip.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

#: Longest template and longest resolved raw group (repository policy).
MAX_TEMPLATE_CHARS = 512
MAX_GROUP_CHARS = 512
#: The roots of the normalized trigger output a template may read.
TRIGGER_ROOTS = frozenset({"subject", "subjects", "params", "origin", "assetId", "entityId"})

_REFERENCE = re.compile(r"\{\{(.*?)\}\}", re.S)
_SEGMENT = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)|\[(\d+)\]")


class GroupKeyTemplateError(ValueError):
    """A ``groupKey`` that does not parse (validation refuses it with ``PIPE_049``)."""


class GroupUnresolved(Exception):
    """A start whose template does not resolve. The start is refused, never defaulted."""

    def __init__(self, template: str, path: str, reason: str) -> None:
        super().__init__(f"group key {template!r}: {path} {reason}")
        self.template = template
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class _Reference:
    text: str
    segments: tuple[str | int, ...]


@dataclass(frozen=True)
class GroupTemplate:
    """A parsed template: literal strings and references, in order."""

    source: str
    parts: tuple[str | _Reference, ...]

    def references(self) -> list[str]:
        return [p.text for p in self.parts if isinstance(p, _Reference)]


def parse_template(source: str) -> GroupTemplate:
    """Parse ``source`` or raise :class:`GroupKeyTemplateError` naming the problem."""
    if not isinstance(source, str) or not source:
        raise GroupKeyTemplateError("the group key template is empty")
    if len(source) > MAX_TEMPLATE_CHARS:
        raise GroupKeyTemplateError(
            f"the group key template is longer than {MAX_TEMPLATE_CHARS} characters"
        )
    parts: list[str | _Reference] = []
    position = 0
    for match in _REFERENCE.finditer(source):
        literal = source[position : match.start()]
        _check_literal(literal)
        if literal:
            parts.append(literal)
        parts.append(_parse_reference(match.group(1).strip()))
        position = match.end()
    tail = source[position:]
    _check_literal(tail)
    if tail:
        parts.append(tail)
    if not any(isinstance(p, _Reference) for p in parts):
        raise GroupKeyTemplateError(
            "the group key template has no {{trigger.*}} reference, so every start would "
            "share one group; omit groupKey for that"
        )
    return GroupTemplate(source=source, parts=tuple(parts))


def _check_literal(literal: str) -> None:
    if "{{" in literal or "}}" in literal:
        raise GroupKeyTemplateError(f"unbalanced '{{{{' or '}}}}' in {literal!r}")


def _parse_reference(text: str) -> _Reference:
    if not text.startswith("trigger"):
        raise GroupKeyTemplateError(
            f"'{{{{{text}}}}}' is not a trigger reference; only {{{{trigger.<path>}}}} may "
            "appear in a group key"
        )
    rest = text[len("trigger") :]
    segments: list[str | int] = []
    position = 0
    for match in _SEGMENT.finditer(rest):
        if match.start() != position:
            break
        segments.append(match.group(1) if match.group(1) is not None else int(match.group(2)))
        position = match.end()
    if position != len(rest) or not segments:
        raise GroupKeyTemplateError(f"'{{{{{text}}}}}' is not a dotted path into the trigger")
    if not isinstance(segments[0], str) or segments[0] not in TRIGGER_ROOTS:
        raise GroupKeyTemplateError(
            f"'{{{{{text}}}}}' reads trigger.{segments[0]}; a group key may read only "
            f"{', '.join(sorted(TRIGGER_ROOTS))}"
        )
    return _Reference(text=text, segments=tuple(segments))


def resolve_template(template: GroupTemplate, trigger_output: dict[str, Any]) -> str:
    """The raw group value of ``template`` over ``trigger_output``.

    Raises :class:`GroupUnresolved` with the missing path.
    """
    out: list[str] = []
    for part in template.parts:
        if isinstance(part, str):
            out.append(part)
            continue
        value: Any = trigger_output
        for segment in part.segments:
            if isinstance(segment, int):
                if not isinstance(value, list) or segment >= len(value):
                    raise GroupUnresolved(template.source, part.text, "does not resolve")
                value = value[segment]
            else:
                if not isinstance(value, dict) or segment not in value:
                    raise GroupUnresolved(template.source, part.text, "does not resolve")
                value = value[segment]
        out.append(_scalar(template.source, part.text, value))
    raw = "".join(out)
    if len(raw) > MAX_GROUP_CHARS:
        raise GroupUnresolved(
            template.source, template.source, f"resolves to more than {MAX_GROUP_CHARS} characters"
        )
    return raw


def _scalar(template: str, path: str, value: Any) -> str:
    if isinstance(value, bool) or value is None or isinstance(value, dict | list):
        raise GroupUnresolved(template, path, "is not a string or a number")
    if isinstance(value, str):
        if not value:
            raise GroupUnresolved(template, path, "is empty")
        return value
    if isinstance(value, int | float):
        return json.dumps(value)
    raise GroupUnresolved(template, path, "is not a string or a number")


def template_for_origin(
    group_key: str | None,
    group_key_by_origin: dict[str, str | None] | None,
    origin_kind: str,
) -> str | None:
    """The template a start of ``origin_kind`` uses; ``None`` = no group."""
    overrides = group_key_by_origin or {}
    if origin_kind in overrides:
        return overrides[origin_kind]
    return group_key


def resolve_group(
    *,
    group_key: str | None,
    group_key_by_origin: dict[str, str | None] | None,
    trigger_output: dict[str, Any],
) -> str:
    """The raw group of one start: ``""`` when the start has none.

    ``""`` means the shared group ``_`` on an ungrouped pipeline and a groupless
    start on a grouped one (the middleware tells them apart by the compiled
    ``grouped`` flag). Raises :class:`GroupUnresolved`; a template that no longer
    parses (it was validated at save) raises it too, so a start is never defaulted.
    """
    origin = trigger_output.get("origin") if isinstance(trigger_output, dict) else None
    origin_kind = str((origin or {}).get("kind") or "") if isinstance(origin, dict) else ""
    source = template_for_origin(group_key, group_key_by_origin, origin_kind)
    if source is None:
        return ""
    try:
        template = parse_template(source)
    except GroupKeyTemplateError as exc:
        raise GroupUnresolved(source, source, f"does not parse: {exc}") from exc
    return resolve_template(template, trigger_output)
