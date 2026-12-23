"""Splitting a stored metadata value into named and loose keys for the content index.

A block's stored value holds keys its version NAMES and, on an open block, keys it does not
(loose keys). The index treats them differently (requirements R-12 to R-14):

* a named key goes to its typed path (``metadata.{ns}.{name}``), and only when its value fits the
  declared type: a value stored while the key was still loose may not (R-14), and one that does
  not fit is left out of the document instead of failing the write;
* a loose key goes nowhere, unless the block's ``loose_blob_index`` switch is on and the version
  is open: then every loose key lands in one flat object at ``metadata.{ns}._loose`` (stored for
  reading, never filtered or sorted), and the words of the loose values also land in
  ``metadata.{ns}._loose_text``, a text field the mapping copies into the free-text spine, which
  is what makes a loose word findable. A flat object cannot feed the spine itself.

Whether a named key is searchable, filterable or sortable is the mapping's business, not this
module's: the mapping carries a typed path only for a flagged field, and ``dynamic: false`` keeps
every other key out of the index while it stays in ``_source``.

Pure functions: no I/O and no AWS imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

__all__ = [
    "LOOSE_KEY",
    "LOOSE_TEXT_KEY",
    "fits_type",
    "index_namespace_value",
    "loose_text",
    "split_named_and_loose",
]

#: The one mapping entry that holds an open block's loose keys.
LOOSE_KEY = "_loose"

#: The text field beside it that carries the words of the loose values into free-text search.
LOOSE_TEXT_KEY = "_loose_text"

_NUMBER_TYPES = frozenset({"number", "integer"})
_STRING_TYPES = frozenset({"string", "text", "enum"})
_DATE_TYPES = frozenset({"date", "datetime"})
_ARRAY = re.compile(r"^array<(.+)>$")
_LATLON = re.compile(r"^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _is_date(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _is_geo_point(value: Any) -> bool:
    if isinstance(value, Mapping):
        return _is_number(value.get("lat")) and _is_number(value.get("lon"))
    if isinstance(value, (list, tuple)):
        return len(value) == 2 and all(_is_number(v) for v in value)
    return isinstance(value, str) and bool(_LATLON.match(value))


def fits_type(declared_type: str, value: Any) -> bool:
    """Whether ``value`` can be indexed at a path of ``declared_type``.

    Conservative on purpose: a value that does not fit is left out of the index (it stays
    stored), so a type the table does not know is accepted rather than refused. A list fits a
    scalar type when every item does, because the index holds any type as an array.
    """
    if value is None:
        return False
    array = _ARRAY.match(declared_type)
    if array:
        items = value if isinstance(value, (list, tuple)) else [value]
        return all(fits_type(array.group(1), item) for item in items)
    if isinstance(value, (list, tuple)):
        return bool(value) and all(fits_type(declared_type, item) for item in value)
    if declared_type in _NUMBER_TYPES:
        return _is_number(value)
    if declared_type in _STRING_TYPES:
        return isinstance(value, (str, int, float, bool, Decimal))
    if declared_type in _DATE_TYPES:
        return _is_date(value)
    if declared_type == "boolean":
        return isinstance(value, bool)
    if declared_type == "geoPoint":
        return _is_geo_point(value)
    return True


def split_named_and_loose(
    value: Mapping[str, Any], field_types: Mapping[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(named keys, loose keys)`` of a stored value; a key is named when a version names it."""
    named = {key: item for key, item in value.items() if key in field_types}
    loose = {key: item for key, item in value.items() if key not in field_types}
    return named, loose


def _leaf_words(value: Any, out: list[str]) -> None:
    if isinstance(value, Mapping):
        for item in value.values():
            _leaf_words(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _leaf_words(item, out)
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (str, int, float, Decimal)):
        text = str(value).strip()
        if text:
            out.append(text)


def loose_text(loose: Mapping[str, Any]) -> str:
    """The values of the loose keys as one string for free-text search (keys are not searched)."""
    words: list[str] = []
    _leaf_words(loose, words)
    return " ".join(words)


def index_namespace_value(
    value: Mapping[str, Any] | None,
    field_types: Mapping[str, str],
    *,
    open: bool,  # the block's own word for it
    loose_blob_index: bool,
) -> dict[str, Any]:
    """The part of one namespace's stored value the content index receives.

    Named keys whose value fits their declared type, plus ``_loose`` and ``_loose_text`` when the
    switch is on for an open block and the value holds loose keys. A value stored as a non-object
    indexes nothing.
    """
    if not isinstance(value, Mapping):
        return {}
    named, loose = split_named_and_loose(value, field_types)
    out = {key: item for key, item in named.items() if fits_type(field_types[key], item)}
    if open and loose_blob_index and loose:
        blob = {key: item for key, item in loose.items() if item is not None}
        out[LOOSE_KEY] = blob
        text = loose_text(blob)
        if text:
            out[LOOSE_TEXT_KEY] = text
    return out
