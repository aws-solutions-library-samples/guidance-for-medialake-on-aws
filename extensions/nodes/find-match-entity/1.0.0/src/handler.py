"""Main handler for the find-match-entity pipeline node (1.1.0).

Finds an existing canonical entity so pipelines can dedupe before creating.

1. **Search** — ``GET /v1/entities?q={term}&type={entityTypeId}``. The search reads the
   OpenSearch projection, which is eventually consistent: an entity created seconds ago
   may not be found. Create Entity 1.2.0's identity keys make that safe (a create with
   the same key returns the existing entity); this node is how a pipeline finds the
   entities a key cannot reach (another spelling, an alias, a missing corroboration).
2. **Verify** — in one of two modes:

   * ``exact`` (1.0.0 behaviour, the default): a match only on external-id equality, then
     a case-insensitive name, then an alias. Search rank is never trusted.
   * ``scored`` (1.1.0): every candidate is scored with
     :func:`medialake_node_core.entity_identity.score_candidate` (token and character
     similarity, the person initial/surname rule, corroboration) and the best goes
     through :func:`decide`: ``link`` at or above Link Threshold, ``review`` at or above
     Review Threshold, else ``create``. For a ``corroborate`` type (people by default) a
     name match alone is capped below the link threshold: it reaches review, never an
     automatic link.

Scored mode searches the name, each alias and, for people, the surname (so "G. Pryce"
finds "Gareth Pryce"), at most :data:`MAX_QUERIES` searches per mention, and merges the
candidates by id.

The result rides ONE success handle (``result``). Route on ``decision`` (scored) or
``matched`` with a conditional-branch. As a Map Items processor it matches every chunk
item and returns ``results`` in item order. Read-only.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.entity_identity import (  # noqa: E402
    DEFAULT_LINK_THRESHOLD,
    DEFAULT_REVIEW_THRESHOLD,
    POLICIES,
    comparable,
    decide,
    default_policy,
    is_resolved,
    score_candidate,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_ENTITY_MATCHED = "FIND_MATCH_ENTITY_MATCHED"
JOURNAL_ENTITY_UNMATCHED = "FIND_MATCH_ENTITY_UNMATCHED"

_DEFAULT_PAGE_SIZE = 25

#: Searches per mention in scored mode (name, aliases, surname).
MAX_QUERIES = 4

#: Most items one chunk may carry: each is up to MAX_QUERIES searches.
MAX_CHUNK_ITEMS = 25

#: Candidates echoed on the result, best first.
MAX_REPORTED_CANDIDATES = 5

_EXACT_METHODS = frozenset({"external_id", "name_exact", "alias_exact"})


def _entities_base_url() -> str:
    """Entity Service base URL — ``ENTITY_SERVICE_URL`` falling back to
    ``ASSET_SERVICE_URL`` (both scope owners sit behind the shared API Gateway)."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "find-match-entity requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL in the environment."
        )
    return base.rstrip("/")


def _walk(data: Any, source_path: str | None) -> Any:
    if not source_path:
        return None
    node: Any = data
    for part in source_path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _extract_str(data: Any, source_path: str | None) -> str | None:
    """Dot-path walk into ``data`` returning a non-empty string or ``None``."""
    node = _walk(data, source_path)
    if isinstance(node, str) and node.strip():
        return node.strip()
    # Tolerate numeric external ids extracted from upstream JSON.
    if isinstance(node, int | float) and not isinstance(node, bool):
        return str(node)
    return None


def _resolve(config: dict[str, Any], data: Any, static_key: str, path_key: str) -> str | None:
    """Resolve a config value: sourcePath extraction wins over the static field."""
    extracted = _extract_str(data, config.get(path_key))
    if extracted:
        return extracted
    static = config.get(static_key)
    if isinstance(static, str) and static.strip():
        return static.strip()
    return None


def _verify(
    candidates: list[dict[str, Any]],
    *,
    external_id_key: str | None,
    external_id_value: str | None,
    name: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Exact mode: ``(entity, matched_by)`` for the first EXACT match, else ``(None, None)``."""
    if external_id_key and external_id_value:
        for candidate in candidates:
            ids = candidate.get("externalIds") or {}
            if str(ids.get(external_id_key, "")) == external_id_value:
                return candidate, "external_id"
    if name:
        wanted = name.casefold()
        for candidate in candidates:
            if str(candidate.get("name") or "").casefold() == wanted:
                return candidate, "name"
        for candidate in candidates:
            aliases = candidate.get("aliases") or []
            if any(str(a).casefold() == wanted for a in aliases):
                return candidate, "alias"
    return None, None


def _number(config: dict[str, Any], name: str, default: float, lo: float, hi: float) -> float:
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"find-match-entity: {name} must be a number") from exc
    if not lo <= value <= hi:
        raise NodeContractError(f"find-match-entity: {name} must be between {lo} and {hi}")
    return value


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    entity_type_id = config.get("entityTypeId")
    if not entity_type_id:
        raise ValueError("Missing 'entityTypeId' in config.")
    mode = str(config.get("mode") or "exact")
    if mode not in ("exact", "scored"):
        raise NodeContractError("find-match-entity: mode must be exact or scored")
    policy = str(config.get("resolution") or "auto")
    if policy == "auto":
        policy = default_policy(entity_type_id)
    if policy not in POLICIES:
        raise NodeContractError(
            f"find-match-entity: resolution must be auto or one of {POLICIES}, not {policy!r}"
        )
    link = _number(config, "linkThreshold", DEFAULT_LINK_THRESHOLD, 0.0, 1.0)
    review = _number(config, "reviewThreshold", DEFAULT_REVIEW_THRESHOLD, 0.0, 1.0)
    if review > link:
        raise NodeContractError("find-match-entity: reviewThreshold must not exceed linkThreshold")
    corroborate = config.get("corroborateWith") or []
    if isinstance(corroborate, str):
        corroborate = [c.strip() for c in corroborate.split(",")]
    try:
        page_size = int(config.get("pageSize", _DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = _DEFAULT_PAGE_SIZE
    return {
        "entity_type_id": str(entity_type_id),
        "mode": mode,
        "policy": policy,
        "link": link,
        "review": review,
        "corroborate_with": [str(c).strip() for c in corroborate if str(c).strip()],
        "fields_path": config.get("corroborateSourcePath") or "",
        "aliases_path": config.get("aliasesSourcePath") or "",
        "page_size": max(1, min(page_size, 100)),
    }


def _search(ctx: NodeContext, s: dict[str, Any], query: str) -> list[dict[str, Any]]:
    response = ctx.http.get(
        f"{_entities_base_url()}/v1/entities",
        params={"q": query, "type": s["entity_type_id"], "pageSize": str(s["page_size"])},
    )
    if not 200 <= response.status_code < 300:
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001 - the status alone is the error
            detail = ""
        msg = f"Entity search failed with status {response.status_code}."
        raise RuntimeError(f"{msg} {detail}" if detail else msg)
    return list(((response.json() or {}).get("data") or {}).get("items") or [])


def _queries(name: str | None, aliases: list[str], ext_value: str | None, s: dict) -> list[str]:
    """Search terms for scored mode, most specific first, de-duplicated, bounded."""
    terms: list[str] = []
    if ext_value:
        terms.append(ext_value)
    if name:
        terms.append(name)
    terms.extend(aliases)
    if s["policy"] == "corroborate" and name:
        tokens = comparable(name).split(" ")
        if len(tokens) >= 2 and len(tokens[-1]) >= 3:
            terms.append(tokens[-1])
    seen: set[str] = set()
    out: list[str] = []
    for term in terms:
        key = term.casefold().strip()
        if key and key not in seen:
            seen.add(key)
            out.append(term)
    return out[:MAX_QUERIES]


def _match_one(
    ctx: NodeContext,
    config: dict[str, Any],
    s: dict[str, Any],
    item: Any,
    *,
    require_query: bool,
) -> dict[str, Any]:
    log = ctx.logger if ctx.logger else logger
    name = _resolve(config, item, "name", "nameSourcePath")
    external_id_key = (config.get("externalIdKey") or "").strip() or None
    external_id_value = _resolve(config, item, "externalIdValue", "externalIdValueSourcePath")
    query = (external_id_value if external_id_key else None) or name
    if not query:
        if require_query:
            raise ValueError(
                "Nothing to match on: provide 'name'/'nameSourcePath' and/or "
                "'externalIdKey' + 'externalIdValue'/'externalIdValueSourcePath'."
            )
        return _row(None, None, query, s, decision="create", outcome="skipped")

    if s["mode"] == "exact":
        candidates = _search(ctx, s, query)
        entity, matched_by = _verify(
            candidates,
            external_id_key=external_id_key,
            external_id_value=external_id_value,
            name=name,
        )
        _journal(log, ctx, s, entity, matched_by, len(candidates))
        return _row(entity, matched_by, query, s)

    raw_aliases = _walk(item, s["aliases_path"]) if s["aliases_path"] else None
    aliases = [str(a) for a in raw_aliases or [] if str(a or "").strip()]
    by_id: dict[str, dict[str, Any]] = {}
    for term in _queries(name, aliases, external_id_value if external_id_key else None, s):
        for candidate in _search(ctx, s, term):
            entity_id = str(candidate.get("entityId") or "")
            if entity_id and entity_id not in by_id:
                by_id[entity_id] = candidate

    fields_source = _walk(item, s["fields_path"]) if s["fields_path"] else item
    fields = fields_source if isinstance(fields_source, dict) else {}
    mention = {
        "name": name or "",
        "aliases": aliases,
        "externalIds": {external_id_key: external_id_value}
        if external_id_key and external_id_value
        else {},
        **{f: fields.get(f) for f in s["corroborate_with"]},
    }
    scores = [
        score_candidate(
            mention,
            candidate,
            entity_type_id=s["entity_type_id"],
            policy=s["policy"],
            corroborate_with=s["corroborate_with"],
            link_threshold=s["link"],
        )
        for candidate in by_id.values()
    ]
    decision = decide(scores, link_threshold=s["link"], review_threshold=s["review"])
    best = decision.best
    entity = by_id.get(best.entity_id) if best and decision.action == "link" else None
    if decision.action == "link":
        outcome = "matched_exact" if best.method in _EXACT_METHODS else "matched_fuzzy"
    elif decision.action == "review":
        outcome = "review"
    else:
        outcome = None
    _journal(log, ctx, s, entity, best.method if entity else None, len(by_id))
    return _row(
        entity,
        best.method if entity else None,
        query,
        s,
        decision=decision.action,
        outcome=outcome,
        best=best,
        candidates=decision.candidates,
    )


def _journal(log, ctx, s, entity, matched_by, n) -> None:
    event = JOURNAL_ENTITY_MATCHED if entity else JOURNAL_ENTITY_UNMATCHED
    log.info(
        event,
        extra={
            "journal_event": event,
            "entity_id": (entity or {}).get("entityId") or "",
            "entity_type_id": s["entity_type_id"],
            "matched_by": matched_by,
            "candidates": n,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )


def _row(
    entity: dict[str, Any] | None,
    matched_by: str | None,
    query: str | None,
    s: dict[str, Any],
    *,
    decision: str | None = None,
    outcome: str | None = None,
    best: Any = None,
    candidates: tuple = (),
) -> dict[str, Any]:
    matched = entity is not None
    row: dict[str, Any] = {
        "matched": matched,
        "entity_id": (entity or {}).get("entityId") or "",
        "matched_by": matched_by,
        "entity": entity or {},
        "query": query,
        "entity_type_id": s["entity_type_id"],
    }
    if s["mode"] == "scored" or outcome == "skipped":
        row["decision"] = decision or ("link" if matched else "create")
        row["score"] = best.score if best else 0.0
        row["candidate_id"] = best.entity_id if best and decision == "review" else ""
        row["candidates"] = [
            {
                "entity_id": c.entity_id,
                "score": c.score,
                "method": c.method,
                "reasons": list(c.reasons),
            }
            for c in candidates[:MAX_REPORTED_CANDIDATES]
        ]
        row["resolution"] = {
            "outcome": outcome,
            "resolved": is_resolved(outcome) if outcome else False,
        }
    return row


def _is_chunk(ctx: NodeContext, data: Any) -> bool:
    return (
        getattr(ctx, "map_block", None) is not None
        and getattr(ctx, "chunk_index", None) is not None
        and isinstance(data, dict)
        and isinstance(data.get("items"), list)
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Match one mention (or, as a Map processor, every chunk item)."""
    config = ctx.config
    s = _settings(config)
    data_payload = inputs.data or {}

    if _is_chunk(ctx, data_payload):
        items = data_payload["items"]
        if len(items) > MAX_CHUNK_ITEMS:
            raise NodeContractError(
                f"find-match-entity: a chunk of {len(items)} items is more than "
                f"{MAX_CHUNK_ITEMS}; lower Map Items' items per chunk"
            )
        results = [_match_one(ctx, config, s, item, require_query=False) for item in items]
        counts: dict[str, int] = {}
        for row in results:
            key = row.get("decision") or ("link" if row["matched"] else "create")
            counts[key] = counts.get(key, 0) + 1
        return NodeOutput(data={"results": results, "counts": counts})

    row = _match_one(ctx, config, s, data_payload, require_query=True)
    # entity_id top-level (empty when unmatched) so downstream entity nodes'
    # inputs.data.entity_id fallback resolves on the matched path.
    out: dict[str, Any] = {"entity_id": row["entity_id"], "matched": row["matched"], "result": row}
    if "decision" in row:
        out["decision"] = row["decision"]
    return NodeOutput(data=out)
