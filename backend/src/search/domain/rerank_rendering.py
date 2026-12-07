"""Canonical document rendering for the rerank pass.

A cross-encoder attends over ``(query, document)`` TEXT, so what each row *presents*
decides whether the comparison means anything. Two rows that are equally relevant but
rendered unequally will score unequally, and the model has no way to tell that the
difference came from the renderer rather than from the content.

RENDERING IS DECLARED PER KIND; RERANKING IS NOT
------------------------------------------------
One model scores every row, whatever its kind. That is deliberate: an asset and a moment
compete for the same page, so scoring them with different models would reintroduce exactly
the incomparability that per-kind projections and rank fusion exist to remove. What differs
per kind is which fields become the text, because an asset has a title and a moment has
transcript.

WHAT EACH KIND RENDERS, AND WHAT IT DOES NOT
--------------------------------------------
Two parts, in this order: the kind's **spine**, then the profile's **bound free-text
fields**.

The spine is what no bound field path can express:

* **asset** — title, then tags.
* **segment** — contributor text in TIME ORDER, then the namespace, then the asset title.
* **entity** — name, then aliases.

CUSTOM FIELDS EXTEND THE RENDERING; THEY DO NOT REPLACE IT
----------------------------------------------------------
A tenant who declares a searchable field in a block, binds it, and enables it on a profile
has said that field carries text worth matching on. Rerank is the stage that decides which
matches win, so a field the retrieval stage searches and the rerank stage cannot read is
scored as if it were empty — the row wins the query and then loses the ordering, for no
reason the tenant can see. So :func:`rendering_plan` derives the rendered paths from the
profile's own ``keyword_fields`` resolved through the activated bindings, which means a
field becomes rerank-visible by the same act that makes it searchable. There is no second
switch to keep in sync, and no hardcoded list to extend per tenant.

**Appended after the spine, not merged into it, and ordered by boost.** Ordering only
decides what survives :data:`MAX_RENDERED_CHARS`, and the spine is what IDENTIFIES the row —
a rendering that keeps a campaign region and drops the title is a document about a region.
Custom fields qualify the row, so they are the right thing to lose first. Within them the
profile's own retrieval ``boost`` is the order, because the author already stated relative
significance there; a separate rendering order would be a second opinion on the same
question.

**Paths already on the spine are not rendered twice.** A profile that binds ``title`` for
keyword search — the shipped default does — would otherwise render it once as spine and once
as a bound field, and a duplicated term is a term the model reads as emphasis the content
does not carry.

Callers that pass no plan get the spine alone, which is exactly the previous behaviour.

Two components the rerank design names are deliberately absent, because the projections do
not carry them and rendering must never read a path that is not mapped:

* the asset **description excerpt**. No field in ``asset`` holds a description and no
  producer writes one — the closest thing is the ``metadata`` residual, whose contents are
  per-tenant and untyped. Rendering an absent field would silently contribute nothing; that
  is fine, but it would look like a working component and stop anyone noticing. Named here
  instead, so adding it later is a decision rather than a discovery. A tenant who *does*
  want one now has a supported route that does not require this list to change: declare a
  free-text description field in a block and bind it, and the plan below renders it.
* the entity **type**. ``entity`` carries ``entity_type_id`` and no type NAME, so
  rendering the type would put an opaque token (``et-person``) into text a cross-encoder
  reads as natural language. An id is noise to a language model: it cannot match a query
  term and it dilutes the fields that can.

WHY CONTRIBUTORS RATHER THAN THE WINNING CONTRIBUTOR
----------------------------------------------------
A merged moment's ``doc_id`` is its highest-scoring contributor's, so the fetched document
carries one segment's ``label``. But the user sees the whole moment — three namespaces'
worth of text over one span — so scoring one contributor's line would score a fraction of
what the row presents. Contributors are already on the row (the merge overlay carries them),
so this costs nothing.

**Time order, not score order.** Concatenated by score, the text reads as a shuffled
transcript, and a cross-encoder over natural language is sensitive to order: "the market
fell. good news arrived." is not the sentence "good news arrived. the market fell." Time
order is the order a human would read.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from domain.field_binding import BindingSet, Operation

__all__ = [
    "EMPTY_RENDERING_PLAN",
    "MAX_RENDERED_CHARS",
    "RENDERED_FIELD_SEPARATOR",
    "RenderingPlan",
    "render_row",
    "render_rows",
    "rendering_plan",
]

#: Separator between a rendering's components.
#:
#: A middle dot rather than a newline or a period. A period would assert sentence boundaries
#: that are not in the data — "Concert" is not a sentence — and a model attending over
#: punctuation would read the assertion. A newline is invisible in most tokenizers, so two
#: components would run together into one word at the seam.
RENDERED_FIELD_SEPARATOR = " · "

#: Ceiling on one rendered document, in characters.
#:
#: A LATENCY AND CORRECTNESS bound, not tidiness. Cross-encoder cost grows with the square
#: of sequence length, so one pathological row — a merged moment with two hundred
#: contributors — would dominate the whole batch's time and push the stage past its budget,
#: degrading the rerank for every other row in the request. Truncation loses tail text; a
#: blown budget loses the entire stage.
#:
#: 2000 characters is roughly 500 tokens, comfortably inside the 512-token window typical of
#: the cross-encoders this stage targets — so text past it would have been dropped by the
#: model anyway, just without anyone deciding to.
MAX_RENDERED_CHARS = 2_000

_ASSET = "asset"
_ENTITY = "entity"

#: The per-kind SPINE fields, most significant first.
#:
#: Ordered because truncation cuts from the END: a title that survives and a tag list that
#: does not is a usable rendering, while the reverse is a row identified only by its tags.
_TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    _ASSET: ("title", "tags"),
    _ENTITY: ("name", "aliases"),
}

#: Paths the SEGMENT spine renders, so a bound field targeting one is not rendered twice.
#:
#: ``label`` is here because the spine renders it through :func:`_contributor_text`, which is
#: not a plain path read and so cannot be deduped by path comparison alone.
_SEGMENT_SPINE_PATHS: frozenset[str] = frozenset({"label", "namespace", "asset_title"})


def _spine_paths(kind: str) -> frozenset[str]:
    """The paths a kind's spine already renders."""
    if kind in _TEXT_FIELDS:
        return frozenset(_TEXT_FIELDS[kind])
    return _SEGMENT_SPINE_PATHS


# ---------------------------------------------------------------------------
# The rendering plan — which bound paths each projection contributes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RenderingPlan:
    """The bound free-text paths each projection renders, most significant first.

    Keyed by PROJECTION rather than by document kind because that is the grain bindings are
    activated at: a field's physical path differs per projection, and the same logical field
    may be bound in only one of them. The caller maps a row's ``document_kind`` to its
    projection — a projection holds exactly one kind — because the mapping between the two is
    an index-management fact and this module is pure.

    Built ONCE per request. Building it per row would resolve the same bindings once for
    every row in the rerank window, and the window is the profile's ``rerank.depth``.
    """

    by_projection: Mapping[str, tuple[str, ...]] = dataclass_field(default_factory=dict)

    def paths_for(self, projection: str) -> tuple[str, ...]:
        return tuple(self.by_projection.get(projection, ()))

    def is_empty(self) -> bool:
        return not any(self.by_projection.values())


#: A plan that adds nothing — every kind renders its spine alone.
EMPTY_RENDERING_PLAN = RenderingPlan()


def rendering_plan(channels: Iterable[Any], bindings: BindingSet) -> RenderingPlan:
    """Derive the rendered paths from a profile's lexical channels and their bindings.

    Args:
        channels: The profile's channels. Only LEXICAL ones contribute: a vector channel has
            no ``keyword_fields``, so there is no author statement about text to read.
        bindings: The activated bindings. A field is resolved through the projection of the
            channel that declares it — never :meth:`BindingSet.resolve_any` — because a path
            resolved in the wrong projection reads a key that does not exist in these
            documents, and would render nothing while looking configured.

    Returns:
        Paths per projection, ordered by descending boost then field id. Fields whose
        :attr:`Operation.KEYWORD` target is unbound are omitted: an unbound field is not
        searchable either, so rendering it would present text the retrieval stage never
        matched on.
    """
    by_projection: dict[str, tuple[str, ...]] = {}
    for channel in channels or ():
        if not getattr(channel, "is_lexical", False):
            continue
        projection = getattr(channel, "projection", "") or ""
        if not projection:
            continue
        resolver = bindings.of(projection)
        # Descending boost, then field id — a total order, so two fields sharing a boost
        # render in the same sequence on every request rather than in dict order.
        ordered = sorted(
            getattr(channel, "keyword_fields", ()) or (),
            key=lambda kb: (-float(kb.boost), kb.field_id),
        )
        paths: list[str] = []
        for keyword_field in ordered:
            physical = resolver.resolve(keyword_field.field_id, Operation.KEYWORD)
            if physical and physical not in paths:
                paths.append(physical)
        if paths:
            # A profile may declare two channels over one projection (different namespace
            # scopes). Merging preserves the first channel's order and appends the rest, so
            # the plan is the union rather than whichever channel was visited last.
            existing = list(by_projection.get(projection, ()))
            existing.extend(p for p in paths if p not in existing)
            by_projection[projection] = tuple(existing)
    return RenderingPlan(by_projection)


def _flatten(value: Any) -> str:
    """One field's value as text, joining a multi-valued field on the separator.

    ``None``, empty strings and empty lists all render as nothing, so an absent field
    contributes no separator either — a rendering full of empty components would read as a
    document about punctuation.
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list | tuple):
        parts = [_flatten(item) for item in value]
        return RENDERED_FIELD_SEPARATOR.join(part for part in parts if part)
    if isinstance(value, int | float):
        return str(value)
    # A dict or anything else is NOT stringified. `str({...})` would put Python repr
    # punctuation into text a language model reads as content.
    return ""


def _contributor_text(document: dict[str, Any]) -> str:
    """A moment's contributors' text, in time order.

    Falls back to the row's own ``label`` when the row is not merged, which is most rows: an
    unmerged segment IS its own single contributor, and there is nothing to concatenate.

    ``label`` and never ``phrase_text``. The phrase surface carries FORWARD PADDING from
    neighbouring segments, which is right for retrieval — it is what makes a phrase spanning
    a boundary findable — and wrong here: it would present a row as containing text that
    belongs to the row after it, and the model would score the row for words it does not
    claim.
    """
    contributors = document.get("contributors")
    if not isinstance(contributors, list) or not contributors:
        return _flatten(document.get("label"))

    def _start(contributor: Any) -> tuple[int, str]:
        start = (contributor or {}).get("start_ms") if isinstance(contributor, dict) else None
        # A contributor with no interval sorts LAST rather than at zero. Sorting it first
        # would put a timeless fact at the head of a transcript it has no place in, and
        # `0` is a real timestamp that a real first segment may hold.
        return (int(start) if isinstance(start, int | float) else 2**62, _flatten(contributor))

    ordered = sorted((c for c in contributors if isinstance(c, dict)), key=_start)
    texts = [_flatten(c.get("label")) for c in ordered]
    return RENDERED_FIELD_SEPARATOR.join(text for text in texts if text)


def _value_at(document: Mapping[str, Any], path: str) -> Any:
    """The document's value at a dotted path, however OpenSearch and the producer stored it.

    **The stored form is MIXED, and that is what this has to handle.** A binding's physical field
    is a dotted path (``metadata.marketing.campaign.region``) because that is what OpenSearch
    queries: it expands dots in a MAPPING field name into object structure, so the query path
    matches the nested mapping. But ``_source`` keeps exactly what the producer wrote, and the asset
    indexer writes the namespace as a single dotted KEY inside a nested ``metadata`` object:

        {"metadata": {"marketing.campaign": {"region": "EMEA"}}}
                      ^^^^^^^^^^^^^^^^^^^^ one flat key, dots and all

    So one path crosses three different storage decisions: ``metadata`` is nested, the namespace is
    flat, the leaf is nested again. Trying the whole path as a literal key fails, and a pure
    segment-by-segment walk fails at ``marketing`` — which is exactly how the rerank stage came to
    report ``rerankNoRenderableRows`` for a row whose custom field was sitting right there in
    ``_source``. Both of the simple strategies were implemented and neither was enough, because the
    real shape is neither.

    Hence: at each node, try the LONGEST run of remaining segments that exists as a key, then
    recurse on the rest. Longest-first because it is the more specific match — with both
    ``{"a": {"b": 1}}`` and ``{"a.b": 2}`` present, ``a.b`` names the second unambiguously while a
    shortest-first walk would silently prefer the first.

    Returns ``None`` when no combination resolves, which :func:`_flatten` renders as nothing.
    """
    segments = path.split(".")
    return _resolve_segments(document, segments)


def _resolve_segments(node: Any, segments: list[str]) -> Any:
    """Walk ``segments`` through ``node``, allowing any segment run to be one flat key."""
    if not segments:
        return node
    if not isinstance(node, Mapping):
        return None
    # Longest run first: `a.b.c`, then `a.b`, then `a`.
    for length in range(len(segments), 0, -1):
        key = ".".join(segments[:length])
        if key in node:
            resolved = _resolve_segments(node[key], segments[length:])
            if resolved is not None:
                return resolved
    return None


def render_row(
    document: dict[str, Any],
    *,
    extra_paths: tuple[str, ...] = (),
) -> str:
    """The text a cross-encoder scores for one row.

    Args:
        document: The row's document, with the merge overlay already applied — the
            contributors this reads are the ones the merge synthesized.
        extra_paths: The profile's bound free-text paths for this row's projection, from
            :meth:`RenderingPlan.paths_for`. Appended after the kind's spine, skipping any
            path the spine already renders. Empty is the default and renders the spine alone.

    Returns:
        The rendering, truncated at :data:`MAX_RENDERED_CHARS`. An EMPTY STRING when the row
        carries no renderable text at all, which the caller must treat as "do not send this
        row to the model": a cross-encoder handed an empty document returns a score for
        nothing, and that score would reorder the row against rows that were actually read.
    """
    kind = str(document.get("document_kind") or "")
    if kind in _TEXT_FIELDS:
        parts = [_flatten(document.get(name)) for name in _TEXT_FIELDS[kind]]
    else:
        # Every timed kind renders as a moment. Keyed on "not asset and not entity" rather
        # than on `== "segment"` so a second timed kind renders correctly the day it exists
        # instead of falling through to an empty string — an unrenderable row is excluded
        # from the rerank, which is a silent quality regression rather than a failure.
        parts = [
            _contributor_text(document),
            _flatten(document.get("namespace")),
            _flatten(document.get("asset_title")),
        ]

    if extra_paths:
        spine = _spine_paths(kind)
        parts.extend(
            _flatten(_value_at(document, path)) for path in extra_paths if path not in spine
        )

    rendered = RENDERED_FIELD_SEPARATOR.join(part for part in parts if part)
    return rendered[:MAX_RENDERED_CHARS]


def render_rows(
    documents: list[dict[str, Any]],
    *,
    plan: RenderingPlan | None = None,
    projection_for_kind: Mapping[str, str] | None = None,
) -> list[tuple[int, str]]:
    """Render many rows, dropping the ones with no text.

    Args:
        documents: The rerank window's documents, in fused order.
        plan: The per-projection bound paths. ``None`` renders every row's spine alone.
        projection_for_kind: How a row's ``document_kind`` maps to the projection whose
            bindings apply. Required alongside ``plan`` — passing a plan without it renders
            the spine alone rather than guessing, because a plan applied under the wrong
            projection reads paths that belong to a different index.

    Returns ``(index, text)`` pairs against the INPUT list, so a caller can map the model's
    scores back onto the rows it actually sent. Returning a list of texts alone would make
    the mapping positional over a filtered list, which is how a score lands on the wrong
    row — and a rerank that reorders by mismatched scores is worse than no rerank, because
    the result looks deliberately ordered.
    """
    if plan is None or projection_for_kind is None:
        rendered = ((i, render_row(document)) for i, document in enumerate(documents))
    else:
        rendered = (
            (
                i,
                render_row(
                    document,
                    extra_paths=plan.paths_for(
                        projection_for_kind.get(str(document.get("document_kind") or ""), "")
                    ),
                ),
            )
            for i, document in enumerate(documents)
        )
    return [(index, text) for index, text in rendered if text]
