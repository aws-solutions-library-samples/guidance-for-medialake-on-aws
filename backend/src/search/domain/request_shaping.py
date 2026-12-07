"""Caller-side shaping of ``POST /search``: which document TYPES, and which FIELDS.

Two optional request parameters, both strictly NARROWING:

* ``types`` — the document kinds the caller wants back (``asset``, ``segment``,
  ``entity``). It can only remove kinds the resolved profile already targets; it can never
  add one. A browse surface such as the assets page asks for ``["asset"]`` so that an
  empty-query, date-sorted page is not filled with timeline moments.
* ``fields`` — the document fields each item should carry, e.g. the fields a card's
  Fields menu has switched on. Identity and ranking fields are ALWAYS kept, so a projected
  item can still be keyed, opened, paginated and explained.

Pure: no AWS, no OpenSearch. The route supplies the vocabulary (which kinds exist, which
fields each projection maps) so this module never imports the infra layer.

Both parameters may arrive in the JSON body (a list, or a comma-separated string) or in
the query string (comma-separated). The body wins when both are present, because it is
the request's canonical shape and the query string exists for callers that forward
parameters verbatim.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.exceptions import ValidationError

#: Accepted spellings of each kind. The plural forms are the PROFILE's target vocabulary
#: (``assets``/``segments``/``entities``); accepting them means a caller echoing a
#: capabilities response's ``targets`` back is not refused for a trailing ``s``.
_KIND_ALIASES: dict[str, str] = {
    "asset": "asset",
    "assets": "asset",
    "segment": "segment",
    "segments": "segment",
    "moment": "segment",
    "moments": "segment",
    "entity": "entity",
    "entities": "entity",
}

#: Upper bound on ``fields``. A projection is a presentation choice; a list longer than
#: every mapped field put together is a malformed request, not a wide card.
MAX_FIELDS = 64

#: Upper bound on one ``fields`` entry. The longest mapped path is far shorter; the bound
#: exists so a malformed request cannot make the 400 echo an arbitrarily long string.
MAX_FIELD_LENGTH = 256

#: Upper bound on ``types`` entries. There are three kinds; the bound keeps the 400 that
#: names unknown entries from echoing an arbitrarily long list back to the caller.
MAX_TYPES = 8
#: ``filters.entities.ids`` / ``.typeIds`` — enough for a handful of `#` tokens, not a
#: bulk lookup; an id is an opaque token, a type id a slug.
MAX_ENTITY_IDS = 32
MAX_ENTITY_TYPE_IDS = 16
MAX_ENTITY_ID_LENGTH = 128

#: Fields every item keeps regardless of ``fields``.
#:
#: Without them a projected item stops being usable as a RESULT: it cannot be keyed
#: (``asset_id``/``doc_id``), rendered by kind (``document_kind``), seeked to
#: (``start_ms``/``end_ms``), explained (``score``/``matched_by``/``highlight``) or told
#: apart from an ordinary hit when it is a merged moment. A caller asking for
#: ``["title"]`` is choosing presentation, not opting out of the result contract.
ALWAYS_INCLUDED: frozenset[str] = frozenset(
    {
        "document_kind",
        "doc_id",
        "asset_id",
        "segment_id",
        "entity_id",
        "namespace",
        "start_ms",
        "end_ms",
        "merged",
        "contributors",
        "contributing_namespaces",
        # The owning asset's card facts on a moment row (see `_attach_owning_assets`), so a
        # moment card shows the fields the reader selected even under a `fields` filter.
        "owning_asset",
        "score",
        "matched_by",
        "matchedBy",
        "highlight",
        "semanticMoment",
        # A live-source asset's open / complete state. Not a mapped field (display only,
        # not filterable): a card draws its Live badge from it whatever columns the
        # caller asked for, and only live-source assets carry it.
        "media_timeline",
    }
)


def _as_list(raw: object, *, name: str) -> list[str] | None:
    """A list of non-empty strings from a list or a comma-separated string, or ``None``."""
    if raw is None or raw == "" or raw == []:
        return None
    if isinstance(raw, str):
        values = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, list):
        if not all(isinstance(v, str) for v in raw):
            raise ValidationError(f"{name} must be a list of strings")
        values = [v.strip() for v in raw]
    else:
        raise ValidationError(
            f"{name} must be a list of strings or a comma-separated string, "
            f"not {type(raw).__name__}"
        )
    cleaned = [v for v in values if v]
    return list(dict.fromkeys(cleaned)) or None


def read_list_param(
    body: Mapping[str, Any], query: Mapping[str, Any] | None, name: str
) -> list[str] | None:
    """Read one list parameter from the body, falling back to the query string."""
    if name in body and body.get(name) not in (None, "", []):
        return _as_list(body.get(name), name=name)
    return _as_list((query or {}).get(name), name=name)


def resolve_types(
    requested: Iterable[str] | None, *, profile_kinds: tuple[str, ...]
) -> tuple[str, ...] | None:
    """The kinds this request may return, or ``None`` for "every kind the profile targets".

    Raises ``ValidationError`` for a name that is not a kind, and for a request whose
    types share nothing with the profile. The second is refused rather than answered with
    an empty page: "no assets" and "this profile does not search assets" are different
    facts, and only one of them is about the library.
    """
    if not requested:
        return None
    requested = list(requested)
    if len(requested) > MAX_TYPES:
        raise ValidationError(f"types accepts at most {MAX_TYPES} entries")
    unknown = [t for t in requested if t.lower() not in _KIND_ALIASES]
    if unknown:
        allowed = ", ".join(sorted({*_KIND_ALIASES.values()}))
        raise ValidationError(
            f"types contains unknown type(s) {[t[:40] for t in unknown]}; allowed: {allowed}"
        )
    wanted = {_KIND_ALIASES[t.lower()] for t in requested}
    # Profile order, so the narrowed set is stable whatever order the caller sent.
    narrowed = tuple(k for k in profile_kinds if k in wanted)
    if not narrowed:
        raise ValidationError(
            f"types {sorted(wanted)} are not searched by this profile "
            f"(it searches {list(profile_kinds)})"
        )
    return narrowed


def narrow_targets(profile_targets: tuple[str, ...], kinds: tuple[str, ...]) -> tuple[str, ...]:
    """The profile target names that still apply once ``kinds`` narrowed the request."""
    return tuple(t for t in profile_targets if _KIND_ALIASES.get(t) in kinds)


def _to_snake(name: str) -> str:
    out: list[str] = []
    for ch in name:
        if ch.isupper():
            out.append("_")
            out.append(ch.lower())
        else:
            out.append(ch)
    return "".join(out).lstrip("_")


def resolve_fields(
    requested: Iterable[str] | None, *, projected_fields: frozenset[str]
) -> tuple[str, ...] | None:
    """Normalise ``fields`` to document paths, or ``None`` for "everything".

    Each entry is a top-level field or a dotted path into one (``metadata.technical``).
    camelCase is accepted because that is how every field reaches the client, but it is
    not blindly converted: some projections map camelCase keys natively (the segment
    projection's ``shotIndex``, ``personId``), so the name is matched AS SENT first and
    only then in snake_case. The top-level segment must be mapped by a projection the
    request searches, so a typo is a 400 rather than a silently blank column. Nested
    segments are resolved the same way against each document at projection time.
    """
    if not requested:
        return None
    requested = list(requested)
    if len(requested) > MAX_FIELDS:
        raise ValidationError(f"fields accepts at most {MAX_FIELDS} entries")
    known = projected_fields | ALWAYS_INCLUDED
    paths: list[str] = []
    unknown: list[str] = []
    for raw in requested:
        if len(raw) > MAX_FIELD_LENGTH:
            raise ValidationError(f"fields entries must be at most {MAX_FIELD_LENGTH} characters")
        segments = raw.split(".")
        if any(not seg for seg in segments):
            unknown.append(raw)
            continue
        head = segments[0]
        if head not in known:
            head = _to_snake(head)
        if head not in known:
            unknown.append(raw)
            continue
        paths.append(".".join([head, *segments[1:]]))
    if unknown:
        raise ValidationError(f"fields contains field(s) no searched projection maps: {unknown}")
    return tuple(dict.fromkeys(paths))


def _key_in(document: Mapping[str, Any], name: str) -> str | None:
    """``name`` as the document spells it — as sent, else snake_case — or ``None``."""
    if name in document:
        return name
    snake = _to_snake(name)
    return snake if snake in document else None


def _pick(document: Mapping[str, Any], path: list[str], out: dict[str, Any]) -> None:
    """Copy ``document[path]`` into ``out`` at the same position, if present."""
    head_name, rest = path[0], path[1:]
    head = _key_in(document, head_name)
    if head is None:
        return
    value = document[head]
    if not rest:
        out[head] = value
        return
    if not isinstance(value, Mapping):
        return
    child = out.get(head)
    if not isinstance(child, dict):
        child = {}
    _pick(value, rest, child)
    if child:
        out[head] = child


def project_item(item: Mapping[str, Any], fields: tuple[str, ...] | None) -> dict[str, Any]:
    """``item`` reduced to ``fields`` plus :data:`ALWAYS_INCLUDED`. ``None`` keeps all."""
    if fields is None:
        return dict(item)
    out: dict[str, Any] = {k: item[k] for k in ALWAYS_INCLUDED if k in item}
    for path in fields:
        _pick(item, path.split("."), out)
    return out


@dataclass(frozen=True)
class EntityFilter:
    """``filters.entities`` normalized: sorted, de-duplicated, non-empty strings only.

    Canonical so two callers asking for the same entities in a different order share one
    result-set key, and so the plan reports exactly what was applied.
    """

    ids: tuple[str, ...] = ()
    type_ids: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.ids or self.type_ids)

    def as_dict(self) -> dict[str, list[str]]:
        return {"ids": list(self.ids), "typeIds": list(self.type_ids)}


def _entity_list(raw: object, *, name: str, limit: int) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValidationError(f"{name} must be a list of strings")
    if len(raw) > limit:
        raise ValidationError(f"{name} accepts at most {limit} entries")
    out: set[str] = set()
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{name} entries must be non-empty strings")
        if len(value) > MAX_ENTITY_ID_LENGTH:
            raise ValidationError(f"{name} entries must be at most {MAX_ENTITY_ID_LENGTH} chars")
        out.add(value.strip())
    return tuple(sorted(out))


def resolve_entity_filter(raw: object, *, scope_types: tuple[str, ...] = ()) -> EntityFilter:
    """Validate ``filters.entities`` into an :class:`EntityFilter`.

    Only ``ids`` and ``typeIds`` are accepted; anything else is a 400, like the rest of
    ``filters``. A type id outside the profile's ``scopeTypes`` (when set) is refused: the
    profile withheld that type from the bar, so a request naming it is shaped for a
    different profile. Ids are NOT existence-checked — a well-shaped unknown id matches
    nothing, which is the right answer and costs no read.
    """
    if raw is None:
        return EntityFilter()
    if not isinstance(raw, dict):
        raise ValidationError("filters.entities must be an object")
    unknown = sorted(k for k in raw if k not in ("ids", "typeIds"))
    if unknown:
        raise ValidationError(
            f"filters.entities accepts only ['ids', 'typeIds']; got {unknown[:5]}"
        )
    ids = _entity_list(raw.get("ids"), name="filters.entities.ids", limit=MAX_ENTITY_IDS)
    type_ids = _entity_list(
        raw.get("typeIds"), name="filters.entities.typeIds", limit=MAX_ENTITY_TYPE_IDS
    )
    if scope_types:
        outside = sorted(set(type_ids) - set(scope_types))
        if outside:
            raise ValidationError(
                f"filters.entities.typeIds {outside} are not offered by this profile "
                f"(it offers {list(scope_types)})"
            )
    return EntityFilter(ids=ids, type_ids=type_ids)
