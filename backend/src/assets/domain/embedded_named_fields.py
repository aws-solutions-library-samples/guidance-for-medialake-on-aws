"""Named fields drawn from a standard's raw tags.

A per-file block (``technical.video``, ``embedded.exif``) names some of its fields with a
``source_tag`` of the form ``<standard>:<path>``. When the worker stores a standard's raw
tags it also fills those named fields on the same row: for each block that names a tag of the
standard, the value at the tag's path is read out of the nested payload, checked against the
block's artifact, and kept only if it fits. A value that fails its field's type is dropped
and the raw tag stays; one bad tag never loses the file's other values.

Pure: no I/O. The caller resolves the blocks (and fails when the schema service is down).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from domain.schema_validator import CompiledArtifact, capabilities_of

#: The ``<standard>:`` prefix of a ``source_tag``.
_TAG_SEPARATOR = ":"

_EXIF_DATETIME = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}:\d{2}:\d{2})$")
_RATIONAL = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*/\s*(-?\d+(?:\.\d+)?)\s*$")
_F_NUMBER = re.compile(r"^\s*[fF]\s*/\s*(\d+(?:\.\d+)?)\s*$")
#: libvips prints an EXIF rational as ``"numerator denominator"`` (``"28 10"``), with a space.
_RATIONAL_PAIR = re.compile(r"^\s*(\d+)\s+(\d+)\s*$")


#: The EXIF tag that holds an exposure as a rational: the field keeps it as text, so the one
#: written form is ``N/D`` in lowest terms (``1/250``), or ``N`` for whole seconds.
_EXPOSURE_TAG_PATH = "exif-ifd2-ExposureTime"
_EXPOSURE_PLAIN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def exposure_text(value: Any) -> str | None:
    """An exposure time as ``N/D`` (lowest terms) or whole seconds; ``None`` when unreadable.

    libvips prints the rational with a space (``"1 250"``), another extractor with a slash
    (``"1/250"``): both give ``"1/250"``. ``"2 1"`` is two seconds and gives ``"2"``. A zero
    denominator, a zero or negative time, or text that is no number gives ``None``, so the
    field is left out rather than stored wrong.
    """
    if not isinstance(value, str):
        return None
    pair = _RATIONAL.match(value) or _RATIONAL_PAIR.match(value)
    if pair:
        top, bottom = float(pair.group(1)), float(pair.group(2))
        if bottom == 0 or top <= 0 or top != int(top) or bottom != int(bottom):
            return None
        divisor = math.gcd(int(top), int(bottom))
        top_i, bottom_i = int(top) // divisor, int(bottom) // divisor
        return str(top_i) if bottom_i == 1 else f"{top_i}/{bottom_i}"
    plain = _EXPOSURE_PLAIN.match(value)
    if plain and float(plain.group(1)) > 0:
        return plain.group(1)
    return None


@dataclass(frozen=True)
class NamedBlock:
    """One per-file block major: its artifact and the tag that fills each named field."""

    namespace: str
    artifact: CompiledArtifact
    #: field name -> ``"<standard>:<path>"``
    tags: Mapping[str, str]


def block_from_artifact(namespace: str, artifact: CompiledArtifact) -> NamedBlock:
    """Read a block's ``sourceTag`` entries off its artifact's capability block."""
    tags: dict[str, str] = {}
    for key, entry in capabilities_of(artifact.compiled_schema).items():
        tag = entry.get("sourceTag")
        if isinstance(tag, str) and tag:
            name = entry.get("name")
            tags[name if isinstance(name, str) and name else key] = tag
    return NamedBlock(namespace=namespace, artifact=artifact, tags=tags)


def tag_standard(tag: str) -> str:
    """The standard of a tag (``"mediainfo:video.width"`` -> ``"mediainfo"``)."""
    return tag.partition(_TAG_SEPARATOR)[0]


def tag_path(tag: str) -> str:
    """The dotted path of a tag (``"mediainfo:video.width"`` -> ``"video.width"``)."""
    return tag.partition(_TAG_SEPARATOR)[2]


def read_path(payload: Any, path: str) -> Any:
    """The value at a dotted path of a nested payload, or ``None`` when it is absent.

    Walks the same grammar ``flatten_standard`` writes: dict keys, and list positions as
    integer segments. A key that itself contains no ``.`` is assumed (the flattener cannot
    tell the two apart either).
    """
    node = payload
    for segment in path.split("."):
        if isinstance(node, dict):
            if segment not in node:
                return None
            node = node[segment]
        elif isinstance(node, list):
            if not segment.isdigit() or int(segment) >= len(node):
                return None
            node = node[int(segment)]
        else:
            return None
    return node


def _property_type(compiled: Mapping[str, Any], name: str) -> str | None:
    prop = (compiled.get("properties") or {}).get(name)
    if not isinstance(prop, Mapping):
        return None
    declared = prop.get("type")
    if isinstance(declared, list):
        declared = next((t for t in declared if t != "null"), None)
    return declared if isinstance(declared, str) else None


def _number(text: str) -> int | float | None:
    """A numeric string as a number: ``"400"``, ``"2.8"``, ``"28/10"``, ``"28 10"`` or ``"f/2.8"``."""
    text = text.strip()
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    match = _F_NUMBER.match(text)
    if match:
        return float(match.group(1))
    match = _RATIONAL.match(text) or _RATIONAL_PAIR.match(text)
    if match and float(match.group(2)) != 0:
        return float(match.group(1)) / float(match.group(2))
    return None


def coerce_value(value: Any, json_type: str | None) -> Any:
    """Make a tag's value fit the field's JSON type where the fit is unambiguous.

    Extractors differ: MediaInfo emits typed JSON, libvips emits strings (``"400"``,
    ``"2024:05:01 10:00:00"``). A string for an ``integer`` or ``number`` field is parsed; an
    EXIF timestamp becomes ISO 8601 (no zone: EXIF carries none). Anything that does not parse
    is returned unchanged and the validator then drops it.
    """
    if isinstance(value, str) and json_type in ("integer", "number"):
        parsed = _number(value)
        if parsed is None:
            return value
        if json_type == "integer":
            return int(parsed) if float(parsed) == int(parsed) else value
        return parsed
    if isinstance(value, str):
        match = _EXIF_DATETIME.match(value.strip())
        if match:
            year, month, day, clock = match.groups()
            return f"{year}-{month}-{day}T{clock}"
    if json_type == "integer" and isinstance(value, float) and value == int(value):
        return int(value)
    return value


def _bad_keys(errors: list[dict]) -> set[str]:
    return {str(e.get("field") or "").split(".")[0] for e in errors}


def named_for_standard(
    standard: str,
    payload: Any,
    blocks: list[NamedBlock],
    validate: Callable[[CompiledArtifact, str, dict], list[dict]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """The named values one standard's payload fills, and the block version of each.

    Args:
        standard: The standard the payload belongs to (``"mediainfo"``).
        payload: The standard's nested payload.
        blocks: Every active per-file block; only those naming a tag of ``standard`` count.
        validate: ``(artifact, namespace, value) -> errors``: the adapter's
            ``validate_payload_against_artifact``.

    Returns:
        ``(named, block_versions)`` keyed by namespace. A block with no value to keep is
        absent from both.
    """
    named: dict[str, dict[str, Any]] = {}
    versions: dict[str, str] = {}
    for block in blocks:
        compiled = block.artifact.compiled_schema
        candidate: dict[str, Any] = {}
        for field_name, tag in block.tags.items():
            if tag_standard(tag) != standard:
                continue
            raw = read_path(payload, tag_path(tag))
            if raw is None or raw == "":
                continue
            json_type = _property_type(compiled, field_name)
            if json_type == "string" and tag_path(tag) == _EXPOSURE_TAG_PATH:
                raw = exposure_text(raw)
                if raw is None:
                    continue
            candidate[field_name] = coerce_value(raw, json_type)
        # Drop the keys that fail until the rest is valid. Each pass removes at least one key
        # or empties the candidate, so the loop ends.
        while candidate:
            errors = validate(block.artifact, block.namespace, candidate)
            if not errors:
                break
            bad = _bad_keys(errors)
            kept = {k: v for k, v in candidate.items() if k not in bad}
            # An error no key explains (a root rule) keeps nothing from this block.
            candidate = kept if len(kept) < len(candidate) else {}
        if candidate:
            named[block.namespace] = candidate
            versions[block.namespace] = block.artifact.resolved_version
    return named, versions
