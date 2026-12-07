"""Materialized result sets — how a fused ordering is paged at all.

App-layer fusion **breaks ``search_after``**, and not as a side effect of reranking: a
fused order is not any index's sort order, so no sort tuple from any channel can resume
it. Re-running fusion per page would be ``O(page x depth)`` work *and* would reorder rows
between pages whenever a score shifted. So under a relevance sort the ordered row
identities are computed once and paged from.

WHAT IS STORED, AND WHAT IS NOT
-------------------------------
Row IDENTITIES plus per-row provenance and the plan's stage summary — never the documents.
Documents are fetched by id, so caching them would double the storage for data that can go
stale independently of the ordering. The ordering is the expensive, unrepeatable part.

THE KEY IS THE WHOLE SAFETY ARGUMENT
------------------------------------
Two requests share a materialized set only if every input that could change the ordering
is identical. The key therefore hashes the tenant, the profile AND ITS REVISION, the
normalized query, the syntax policy, filters, sort, targets, namespace scope, the fusion
and rerank parameters, the semantic flag, the deleted/version toggles, and the principal's
effective access scope.

* ``profile_revision`` in the key means **a republish invalidates automatically** — no
  eviction pass, no chance of serving an order the current profile would not produce.
* ``access_scope`` is in the key **today**, with a constant value, because access is
  currently ``tenant_id`` + lifecycle only. The moment authorization becomes
  principal-dependent, sharing a set is a disclosure — and a cache that outlives its
  isolation assumption is the worst failure available here. Carrying the component now
  makes switching it on a change of VALUE, not of SHAPE.
* **``page_size`` is deliberately NOT in the key.** Paging within one materialized set is
  the entire point; keying on it would re-materialize on every page-size change.

**When in doubt, do not normalize.** A key that is too specific costs a cache MISS, and a
miss is a latency event that re-runs the pipeline. A key that is too loose serves one
query's ordering for another — a wrong answer that looks entirely normal. The asymmetry is
total, so only normalizations that provably cannot change the result set are applied.

"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "BOUNDED_BY_FUSION_DEPTH",
    "RESULT_SET_TTL_SECONDS",
    "TENANT_UNIFORM_ACCESS_SCOPE",
    "MaterializedResultSet",
    "ResultPage",
    "ResultRow",
    "ResultSetTenantMismatch",
    "normalize_query_text",
    "page_of",
    "result_set_key",
]

#: How long a materialized set stays valid, in seconds.
#:
#: **A correctness bound, not a tuning knob.** Long enough to page a bounded set at human
#: speed; short enough that a reindex cannot serve a stale ordering for long. Configuration
#: changes do not rely on it at all — those invalidate by key through ``profile_revision``,
#: so this is a floor on staleness from DATA changes only.
RESULT_SET_TTL_SECONDS = 600

#: The access-scope component while authorization is tenant-uniform.
#:
#: A literal rather than an omission, so turning on principal-dependent authorization
#: changes this VALUE and every existing entry's key changes with it. Omitting the
#: component would make that a schema change to the key, which is the kind of change that
#: gets forgotten — and forgetting it here is a cross-principal disclosure.
TENANT_UNIFORM_ACCESS_SCOPE = "tenant-uniform"

#: Named reason returned when a caller pages past the materialized bound.
#:
#: NOT an empty page. An empty page reads as "no more matches", which is false: there are
#: more matches and this service has chosen not to rank them. The count endpoints report
#: the true total, so the two together are honest — "12,450 matches, 300 page-able" is
#: exactly how web search behaves.
BOUNDED_BY_FUSION_DEPTH = "resultsBoundedByFusionDepth"


class ResultSetTenantMismatch(Exception):
    """A stored result set was read under a different tenant than it was written for.

    Its own exception because it must never be recoverable-by-ignoring. The tenant is in
    the key AND in the partition key, so reaching this means either a hash collision or a
    mis-scoped query — and the safe response to both is to fail, not to fall back to
    re-running the pipeline as though nothing happened.
    """


@dataclass(frozen=True)
class ResultRow:
    """One row's IDENTITY in the materialized ordering, not its content.

    ``matched_by``, ``score`` and ``overlay`` ride along because they are outputs of the
    pipeline that produced this ordering and cannot be recomputed from the document —
    re-deriving them would mean re-running fusion, which is the thing being avoided.
    """

    doc_id: str
    document_kind: str
    #: Channels that retrieved this row, in stable channel order.
    matched_by: tuple[str, ...] = ()
    #: The fused score. Carried for explainability; the ORDER is the position in the list.
    score: float | None = None
    #: The asset this row belongs to, for the diversity cap and for grouping.
    asset_id: str | None = None
    #: Fields the pipeline SYNTHESIZED that no stored document holds — today, a merged
    #: moment's widened span and contributor list.
    #:
    #: This is not a document cache and does not weaken the "identities, never documents"
    #: rule: the overlay is what the pipeline COMPUTED, which is precisely the part that
    #: cannot be fetched back. Without it, a merged row's ``doc_id`` is its representative
    #: contributor's, so re-fetching renders three agreeing namespaces as one plain
    #: segment — a silent loss of the only thing that made the row a moment.
    overlay: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "docId": self.doc_id,
            "documentKind": self.document_kind,
            "matchedBy": list(self.matched_by),
            "score": self.score,
            "assetId": self.asset_id,
        }
        # Omitted when empty, which is the common row. Writing `{}` on every row would
        # grow the payload toward the item-size ceiling for no information.
        if self.overlay:
            row["overlay"] = dict(self.overlay)
        return row

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ResultRow:
        return cls(
            doc_id=str(raw.get("docId") or ""),
            document_kind=str(raw.get("documentKind") or ""),
            matched_by=tuple(raw.get("matchedBy") or ()),
            score=raw.get("score"),
            asset_id=raw.get("assetId"),
            overlay=dict(raw.get("overlay") or {}),
        )


@dataclass(frozen=True)
class MaterializedResultSet:
    """One query's ordered rows, computed once and paged from."""

    key: str
    tenant_id: str
    profile_id: str
    profile_revision: int
    rows: tuple[ResultRow, ...] = ()
    #: The bound the ordering was materialized at (``fusion.depth``). Stored rather than
    #: recomputed so a profile edited mid-paging cannot change what "past the end" means
    #: for a set that is already fixed.
    bounded_at: int = 0
    #: What each stage did, for the plan. Stored because the plan must describe the
    #: pipeline that produced THIS ordering, not the one a later page would produce.
    stages: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "tenantId": self.tenant_id,
            "profileId": self.profile_id,
            "profileRevision": self.profile_revision,
            "rows": [r.as_dict() for r in self.rows],
            "boundedAt": self.bounded_at,
            "stages": dict(self.stages),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MaterializedResultSet:
        return cls(
            key=str(raw.get("key") or ""),
            tenant_id=str(raw.get("tenantId") or ""),
            profile_id=str(raw.get("profileId") or ""),
            profile_revision=int(raw.get("profileRevision") or 0),
            rows=tuple(ResultRow.from_dict(r) for r in raw.get("rows") or ()),
            bounded_at=int(raw.get("boundedAt") or 0),
            stages=dict(raw.get("stages") or {}),
        )

    def for_tenant(self, tenant_id: str) -> MaterializedResultSet:
        """Return self, or raise if this set belongs to another tenant."""
        if self.tenant_id != tenant_id:
            raise ResultSetTenantMismatch(
                f"result set {self.key!r} was materialized for tenant "
                f"{self.tenant_id!r} and was read under {tenant_id!r}"
            )
        return self


@dataclass(frozen=True)
class ResultPage:
    """One page taken out of a materialized ordering."""

    rows: tuple[ResultRow, ...]
    #: Offset the NEXT page starts at, or ``None`` when there is no next page.
    next_offset: int | None
    #: Set when the caller has reached the materialized bound rather than the end of the
    #: matches. Named, because "there are no more" and "we stopped ranking" are different
    #: facts with different remedies.
    bounded_reason: str | None = None

    @property
    def has_more(self) -> bool:
        return self.next_offset is not None


def page_of(result_set: MaterializedResultSet, *, offset: int = 0, page_size: int) -> ResultPage:
    """Take one page out of a materialized ordering.

    Args:
        result_set: The whole ordered set.
        offset: How many rows to skip. Negative is treated as 0 — a bookmarked or
            hand-edited cursor must not 500, and page 1 is the honest interpretation.
        page_size: How many rows to return. Must be at least 1.

    Returns:
        The page, the next offset, and a NAMED reason when the caller has run into the
        materialized bound rather than the end of the matches.

    **Landing exactly on the end of the rows is reported as bounded when the set is
    full.** A set materialized to its bound cannot distinguish "the corpus ended here"
    from "we stopped ranking here", so the honest answer is the one that admits the bound
    exists. A shorter-than-bound set genuinely ended, and says nothing.
    """
    if page_size < 1:
        raise ValueError(f"page_size must be at least 1, got {page_size}")

    start = max(0, offset)
    rows = result_set.rows[start : start + page_size]
    end = start + len(rows)
    exhausted = end >= len(result_set.rows)
    at_bound = bool(result_set.bounded_at) and len(result_set.rows) >= result_set.bounded_at

    return ResultPage(
        rows=rows,
        next_offset=None if exhausted else end,
        # Reported when the ordering stops at the bound, whether the caller has just
        # consumed the last page or asked for one past it. Both are the same fact: there
        # are more matches and none of them are rankable here.
        bounded_reason=BOUNDED_BY_FUSION_DEPTH if exhausted and at_bound else None,
    )


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------


def normalize_query_text(text: str) -> str:
    """Collapse whitespace and case in the query text.

    Both are provably irrelevant to the result set: the analyzers lowercase, and repeated
    whitespace produces the same token stream. Nothing else about the text is touched —
    punctuation, quoting and operators all change what is parsed, so normalizing them
    would risk serving one query's ordering for another.
    """
    return " ".join(text.split()).casefold()


def result_set_key(
    *,
    tenant_id: str,
    profile_id: str,
    profile_revision: int,
    query_text: str,
    syntax: dict[str, Any],
    filters: dict[str, Any] | None,
    sort: str,
    order: str,
    targets: tuple[str, ...],
    channels: tuple[str, ...],
    namespaces: dict[str, tuple[str, ...]] | None,
    scope_filters: tuple[dict[str, Any], ...] = (),
    fusion: dict[str, Any] | None = None,
    rerank: dict[str, Any] | None = None,
    merge_moments: bool = False,
    semantic: bool = False,
    include_deleted: bool = False,
    access_scope: str = TENANT_UNIFORM_ACCESS_SCOPE,
) -> str:
    """A deterministic key for one query's materialized ordering.

    Every argument is an input that can change the ORDER or the MEMBERSHIP of the result
    set. Anything that changes only the presentation of a page — ``page_size``, the offset,
    whether the caller wants highlights — is deliberately absent, because paging within one
    materialized set is the whole reason the set exists.

    ``access_scope`` is required-with-a-default rather than optional-and-ignored: the
    component has to be in the hash from the start so that enabling principal-dependent
    authorization is a change of value. See :data:`TENANT_UNIFORM_ACCESS_SCOPE`.

    Returns:
        A hex digest. Not reversible and not meant to be read — the plan reports the
        pipeline, not the key, so nothing downstream should parse it.
    """
    payload = {
        "v": 1,
        "tenant": tenant_id,
        "profile": profile_id,
        # Not "the profile as it is now" but the exact revision that produced this
        # ordering. A republish therefore cannot serve an order it would not produce.
        "revision": int(profile_revision),
        "access": access_scope,
        "q": normalize_query_text(query_text or ""),
        "syntax": syntax or {},
        "filters": filters or {},
        "sort": sort or "relevance",
        "order": order or "desc",
        "targets": sorted(targets or ()),
        # Channel IDS, in the order they were fused. Order is significant: fusion
        # tie-breaks on it, so two requests fusing the same channels in a different order
        # are two different orderings and must not share a set.
        "channels": list(channels or ()),
        "namespaces": {k: sorted(v) for k, v in sorted((namespaces or {}).items())},
        "scopeFilters": list(scope_filters or ()),
        "fusion": fusion or {},
        "rerank": rerank or {},
        # Merging collapses overlapping moments into one row before fusion, so it changes
        # MEMBERSHIP. A request may switch it off (`mergeMoments: false`), and the two
        # orderings of one query must not share a set — page 2 of the unmerged list
        # would otherwise be served from the merged one.
        "mergeMoments": bool(merge_moments),
        "semantic": bool(semantic),
        "includeDeleted": bool(include_deleted),
    }
    # `sort_keys` makes the serialization canonical, so two dicts built in different orders
    # hash identically; `default=str` means an unexpected value type degrades to a stable
    # string rather than raising — a key that is too specific costs a miss, and a miss is
    # a latency event.
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
