"""Rule → OpenSearch translation, shared by the API and the evaluator worker.

This lives in the domain layer on purpose. Rule **preview** (what would this rule
match?) and rule **evaluation** (what does this rule match?) have to give the
same answer, so they must not have two translations of the same predicate — a
preview that disagrees with the evaluator is worse than no preview.

Kept free of AWS imports: the caller supplies the search client.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger(child=True)


class RuleMatchTruncatedError(RuntimeError):
    """A rule matched more assets than the cap, so the match set is partial.

    Raised only for callers that would otherwise reconcile membership from it.
    """


class RulePaginationUnsafeError(RuntimeError):
    """A multi-page scan could not be made consistent.

    Raised only for callers that reconcile membership: without a point-in-time
    view, concurrent indexing between pages can drop a document, and a dropped
    document reads as "no longer matches" and removes an asset.
    """


#: Field carrying the asset id inside the document. The OpenSearch ``_id`` is
#: ``"{tenant_id}:{asset_id}"`` (see ``assets/workers/index_assets/
#: search_gateway.py::_doc_id``), so it must never be used as an asset id.
_ASSET_ID_FIELD = "asset_id"

#: Unique sort tiebreak, mirroring the search service's ``_TIEBREAK``.
#:
#: ``doc_id`` rather than ``asset_id``: the search service guarantees ``doc_id`` is
#: globally unique, which is what a ``search_after`` cursor needs — a cursor built on a
#: field that repeats can skip or duplicate rows between pages. ``asset_id`` was
#: outright unsafe under the old unified ``content-search`` index, where an asset and its
#: segments shared it; the per-kind ``asset`` projection holds only assets, so it
#: would probably do now. Kept on ``doc_id`` anyway, because "probably unique" is not a
#: property to build pagination on and the guarantee belongs to another domain's schema.
_TIEBREAK_FIELD = "doc_id"

#: Mirrors ``search.domain.query_builder.DOCUMENT_KIND_FIELD``.
DOCUMENT_KIND_FIELD = "document_kind"

#: The kinds a collection may contain, mirroring
#: ``search.domain.profile.TARGET_DOCUMENT_KINDS["assets"]``. Collections group
#: assets, never timeline segments.
ASSET_DOCUMENT_KINDS: tuple[str, ...] = ("asset",)

#: How long a point-in-time view is held. Only needs to outlive one paginated
#: scan; the cap bounds how long that can be.
_PIT_KEEP_ALIVE = "2m"

#: Mirrors ``RuleType.SEMANTIC``. Held as a literal so this module stays free of
#: a domain-models import, matching its "no AWS, no heavy imports" contract; the
#: value is pinned by a test against the enum.
_SEMANTIC_RULE_TYPE = "semantic"

#: Hard cap on matches pulled per rule so one broad rule cannot exhaust memory.
MAX_MATCHES = int(os.environ.get("RULE_MATCH_LIMIT", "10000"))
_PAGE_SIZE = 1000


def unevaluable_rule_ids(rules: Any) -> list[str]:
    """Ids of rules this build cannot evaluate.

    Currently only semantic rules, which need an embeddings provider and a
    hybrid/semantic search profile (deferred — Q7).

    This lives here, beside the shared translation, for the same reason that does:
    the API's evaluate path and the evaluator worker must agree. They previously
    each carried their own ``if rule.rule_type == "semantic": continue``, and both
    copies had the same defect — skipping the rule but reconciling anyway, which
    hands BIDIRECTIONAL reconciliation a match set missing everything that rule
    contributed and deletes those assets. One predicate means enabling semantic
    matching later is a single edit rather than two that can drift.
    """
    return [
        rule.rule_id for rule in rules if getattr(rule, "rule_type", None) == _SEMANTIC_RULE_TYPE
    ]


def _clause(condition: Any) -> dict[str, Any] | None:
    """Translate one rule condition into an OpenSearch clause."""
    field = condition.field
    operator = condition.operator
    value = condition.value

    if operator == "equals":
        return {"term": {field: value}}
    if operator == "not_equals":
        return {"bool": {"must_not": [{"term": {field: value}}]}}
    if operator == "contains":
        return {"match": {field: value}}
    if operator == "in":
        return {"terms": {field: value if isinstance(value, list) else [value]}}
    if operator == "not_in":
        return {
            "bool": {
                "must_not": [{"terms": {field: value if isinstance(value, list) else [value]}}]
            }
        }
    if operator in {"gt", "gte", "lt", "lte"}:
        return {"range": {field: {operator: value}}}
    if operator == "exists":
        return {"exists": {"field": field}}

    logger.warning("Unsupported rule operator — condition ignored", extra={"operator": operator})
    return None


def build_query(rule: Any) -> dict[str, Any]:
    """Compile a rule into an OpenSearch bool query.

    ``AND`` maps to ``must``; ``OR`` to ``should`` with ``minimum_should_match: 1``.
    A rule whose conditions cannot be compiled matches **nothing** rather than
    everything — silently widening a rule to match-all would mass-add assets.
    """
    clauses = [c for c in (_clause(cond) for cond in rule.conditions) if c is not None]
    if not clauses:
        return {"query": {"bool": {"must_not": [{"match_all": {}}]}}}

    if rule.logical_operator == "OR":
        return {"query": {"bool": {"should": clauses, "minimum_should_match": 1}}}
    return {"query": {"bool": {"must": clauses}}}


def _open_pit(client: Any, tenant_id: str, *, require: bool) -> str | None:
    """Open a point-in-time view, or ``None`` if the backend has no PIT.

    Only opened once a second page is needed. A single-page result is already
    consistent, so the common case costs nothing.

    ``require`` is set by callers that reconcile membership. For them a missing
    snapshot is not a cosmetic degradation: concurrent indexing between pages can
    drop a document, and a dropped document reads as "no longer matches" and
    deletes an asset. Those callers get an exception instead of a quietly
    inconsistent scan.
    """
    try:
        response = content_indexes.open_pit(
            client, Family.ASSETS, DocumentKind.ASSET, tenant=tenant_id, keep_alive=_PIT_KEEP_ALIVE
        )
    except Exception as exc:  # noqa: BLE001 - availability probe
        if require:
            raise RulePaginationUnsafeError(
                "Rule matched more than one page but no point-in-time view is "
                "available; refusing to reconcile from a possibly inconsistent scan"
            ) from exc
        logger.warning("Point-in-time unavailable — paginating without a snapshot")
        return None

    pit_id = (response or {}).get("pit_id") or (response or {}).get("id")
    if not pit_id and require:
        raise RulePaginationUnsafeError(
            "Point-in-time response carried no pit_id; refusing to reconcile "
            "from a possibly inconsistent scan"
        )
    return pit_id


def _close_pit(client: Any, pit_id: str | None) -> None:
    """Release the snapshot. Failure to close is logged, never raised."""
    if not pit_id:
        return
    try:
        client.delete_pit(body={"pit_id": [pit_id]})
    except Exception:  # noqa: BLE001 - the keep_alive expiry is the backstop
        logger.warning("Failed to close point-in-time view")


def matching_asset_ids(
    client: Any,
    tenant_id: str,
    rule: Any,
    *,
    max_matches: int = MAX_MATCHES,
    fail_on_truncation: bool = False,
) -> set[str]:
    """Run a rule against the tenant's assets index and collect matching **asset ids**.

    Tenant isolation is not negotiable: every page goes through ``content_indexes``,
    which ANDs the tenant and ``document_kind: asset`` terms in regardless of what the
    rule's conditions say, so segment documents sharing ``assets_{t}`` never become
    members. No lifecycle clauses are added: membership follows the rule as written.

    Three things about the target index drive the shape of this query, and getting
    any of them wrong produces wrong membership rather than an error:

    * The ``document_kind`` term is load-bearing: ``assets_{t}`` holds segments too,
      and a forty-segment video would otherwise contribute forty-one hits, adding
      segments as members while consuming the ``max_matches`` budget forty times faster.
    * The document ``_id`` is ``"{tenant_id}:{asset_id}"``, not the asset id, so
      the asset id has to be read from ``_source``. Collecting ``_id`` produced
      membership rows whose ids matched no asset.
    * The ``search_after`` cursor sorts on ``doc_id``, the globally unique field the
      search service maintains for exactly this purpose, not on ``asset_id``.

    ``fail_on_truncation`` exists because the two callers need opposite things
    from the ``max_matches`` cap:

    * **Preview** wants a bounded sample — hitting the cap is fine and expected.
    * **Evaluation** must never act on a capped set. Reconciliation is
      BIDIRECTIONAL, so a rule matching more than ``max_matches`` would return a
      partial set that reads as "the rest no longer match" and DELETE those
      assets, silently, on every run. Evaluation therefore passes ``True`` and
      gets :class:`RuleMatchTruncatedError` instead of a partial answer.
    """
    query = build_query(rule)
    bool_body = query["query"]["bool"]
    filters = bool_body.setdefault("filter", [])
    # Assets only — never their segments. Also added by content_indexes; kept in the
    # rule body so the compiled query states it.
    filters.append({"terms": {DOCUMENT_KIND_FIELD: list(ASSET_DOCUMENT_KINDS)}})

    body: dict[str, Any] = {
        **query,
        "size": _PAGE_SIZE,
        # The asset id must come from the document; _id is tenant-prefixed.
        "_source": [_ASSET_ID_FIELD],
        # Unique tiebreak so a cursor resumes exactly where it stopped.
        "sort": [{_TIEBREAK_FIELD: {"order": "asc", "unmapped_type": "keyword"}}],
    }

    asset_ids: set[str] = set()
    search_after: list[Any] | None = None
    pit_id: str | None = None
    truncated = False
    try:
        while True:
            if len(asset_ids) >= max_matches:
                # More may remain beyond the cap: the set is not authoritative.
                truncated = True
                break

            page_body = dict(body)
            if search_after:
                page_body["search_after"] = search_after
            if pit_id:
                response = content_indexes.search_with_pit(
                    client,
                    Family.ASSETS,
                    DocumentKind.ASSET,
                    tenant=tenant_id,
                    pit_id=pit_id,
                    keep_alive=_PIT_KEEP_ALIVE,
                    body=page_body,
                    lifecycle=False,
                )
            else:
                response = content_indexes.search(
                    client,
                    Family.ASSETS,
                    DocumentKind.ASSET,
                    tenant=tenant_id,
                    body=page_body,
                    lifecycle=False,
                )

            hits = (response.get("hits") or {}).get("hits") or []
            if not hits:
                break
            for hit in hits:
                asset_id = (hit.get("_source") or {}).get(_ASSET_ID_FIELD)
                if asset_id:
                    asset_ids.add(str(asset_id))

            if len(hits) < _PAGE_SIZE:
                # Complete result from a single consistent view.
                break

            if pit_id is None:
                # A second page is needed, so consistency starts to matter. Open a
                # snapshot and rescan under it so every page comes from one view.
                pit_id = _open_pit(client, tenant_id, require=fail_on_truncation)
                if pit_id:
                    asset_ids.clear()
                    search_after = None
                    continue

            search_after = hits[-1].get("sort")
            if not search_after:
                break
    finally:
        _close_pit(client, pit_id)

    if truncated:
        logger.warning(
            "Rule matched more assets than the cap",
            extra={
                "rule_id": getattr(rule, "rule_id", ""),
                "max_matches": max_matches,
            },
        )
        if fail_on_truncation:
            raise RuleMatchTruncatedError(
                f"Rule matched more than {max_matches} assets; "
                "refusing to reconcile from a partial match set"
            )
    return asset_ids
