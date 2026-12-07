"""``GET /entities/{id}/activity`` — an entity's change history.

Read from the Activity index (the relay keeps it current; DynamoDB is
authoritative and can rebuild it). Newest first, default 50 and at most 100 per
page, paged with a signed cursor bound to the caller, the entity and the filters.

Filters: ``kind`` (comma-separated), ``actorType``, ``runId``, ``batchId``,
``from`` and ``to`` (ISO-8601 bounds on ``occurredAt``; an unparsable bound, or
``from`` after ``to``, is a 400).

Permissions are applied inside the query, before paging and counting, so neither
the rows nor ``groupSummaries`` include what the caller may not see: face rows
need ``entities.faces:read``, evidence rows ``entities.evidence:read``,
match-exclusion rows ``entities.match-exclusions:read`` (the single routes' own
strings), and metadata rows need a ``write``/``promote``/``rollback`` metadata grant
on the row's namespace, which is the rule that lets the version diff route show
values. Prompt rows need ``prompts:read``; no prompt kind exists yet, so the rule
costs nothing today and cannot be forgotten when one is added.

Related objects are authorized in one batched check per object type, memoized for the
request (:class:`RelatedAccess`). Related entities the caller cannot read, or that no
longer exist, come back as placeholders; related assets are placeholders unless the
caller holds ``assets:read``.

An unavailable index is ``503 ACTIVITY_UNAVAILABLE``; there is no table-scan
fallback.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain import write_errors as we
from domain.activity import ACTOR_TYPES, KINDS
from handler import app, tracer
from infra.activity_index import ActivityIndexError, search_activity
from infra.cursors import CursorError, decode_cursor, encode_cursor
from infra.repositories import EntityRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError
from shared_utilities.metadata_grants import NAMESPACE_WILDCARD, is_prefix_entry, prefix_of
from shared_utilities.metadata_grants_resolution import resolve_effective_grants

_repository = EntityRepository()

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100
_RECOGNISED = frozenset(
    {"pageSize", "cursor", "kind", "actorType", "runId", "batchId", "from", "to"}
)

#: Kind prefixes and the permission a caller needs to see rows of that kind.
_GATED_KINDS: dict[str, str] = {
    "face.": "entities.faces:read",
    "evidence.": "entities.evidence:read",
    # Voice registry rows say which voice cluster a person is bound to:
    # voice evidence, behind the same grant.
    "voice.": "entities.evidence:read",
    "match_exclusion.": "entities.match-exclusions:read",
    "prompt.": "prompts:read",
}

#: Kind prefix of rows scoped to a metadata namespace (``metadata.written`` and so on).
_METADATA_KIND_PREFIX = "metadata."

#: Metadata actions that let a caller read what a namespace write changed. The same three
#: the version diff route accepts (``versioned_metadata._DIFF_VALUE_ACTIONS``).
_METADATA_READ_ACTIONS = frozenset({"write", "promote", "rollback"})


class ActivityUnavailableError(MediaLakeError):
    def __init__(self) -> None:
        super().__init__(
            "entity activity is temporarily unavailable; retry shortly",
            error_code=we.ACTIVITY_UNAVAILABLE,
            status_code=503,
        )


def _query_filters(params: dict[str, str]) -> list[dict[str, Any]]:
    filters: list[dict[str, Any]] = []
    if params.get("kind"):
        kinds = sorted({k.strip() for k in params["kind"].split(",") if k.strip()})
        unknown = [k for k in kinds if k not in KINDS]
        if unknown:
            raise BadRequestError(f"unknown activity kind(s): {', '.join(unknown)}")
        filters.append({"terms": {"kind": kinds}})
    if params.get("actorType"):
        if params["actorType"] not in ACTOR_TYPES:
            raise BadRequestError(f"unknown actorType '{params['actorType']}'")
        filters.append({"term": {"actorType": params["actorType"]}})
    for name in ("runId", "batchId"):
        if params.get(name):
            filters.append({"term": {name: params[name]}})
    bounds = {
        op: _time_bound(key, params[key])
        for op, key in (("gte", "from"), ("lte", "to"))
        if params.get(key)
    }
    if len(bounds) == 2 and bounds["gte"] > bounds["lte"]:
        raise BadRequestError("'from' must not be after 'to'")
    if bounds:
        filters.append({"range": {"occurredAt": bounds}})
    return filters


def _time_bound(name: str, value: str) -> str:
    """An ISO-8601 bound as the fixed-width UTC stamp ``occurredAt`` is stored in.

    Rejects what OpenSearch would otherwise turn into an opaque 500 (or, worse, a date
    math expression such as ``now-1d``, which is not an ISO-8601 timestamp).
    """
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise BadRequestError(f"'{name}' must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _metadata_grants(ctx: Any) -> list[Any]:
    """The caller's effective metadata grants (authorizer-injected, or read directly)."""
    return resolve_effective_grants(ctx)


def _metadata_filter(ctx: Any) -> dict[str, Any] | None:
    """Hide metadata rows of namespaces the caller holds no read-values grant on.

    ``None`` means no restriction (a grant over every namespace). Mirrors the matcher
    (:func:`shared_utilities.metadata_grants.grants_allow`): an exact name, the ``*``
    wildcard, or a ``prefix.*`` entry on a dot boundary, on a grant that covers the
    entity scope. A caller with no grants sees no metadata rows, which is the diff
    route's own deny-by-default.
    """
    names: set[str] = set()
    prefixes: set[str] = set()
    for grant in _metadata_grants(ctx):
        if not _METADATA_READ_ACTIONS.intersection(grant.actions):
            continue
        if grant.scopes is not None and "entity" not in grant.scopes:
            continue
        for entry in grant.namespaces:
            if entry == NAMESPACE_WILDCARD:
                return None
            if is_prefix_entry(entry):
                prefixes.add(prefix_of(entry))
            else:
                names.add(entry)
    allowed: list[dict[str, Any]] = []
    if names or prefixes:
        allowed.append({"terms": {"namespace": sorted(names | prefixes)}})
    allowed.extend({"prefix": {"namespace": f"{prefix}."}} for prefix in sorted(prefixes))
    return {
        "bool": {
            "should": [
                {"bool": {"must_not": [{"prefix": {"kind": _METADATA_KIND_PREFIX}}]}},
                *allowed,
            ],
            "minimum_should_match": 1,
        }
    }


def _permission_filters(ctx: Any) -> list[dict[str, Any]]:
    filters: list[dict[str, Any]] = []
    hidden = [
        prefix for prefix, permission in _GATED_KINDS.items() if not ctx.has_permission(permission)
    ]
    if hidden:
        filters.append({"bool": {"must_not": [{"prefix": {"kind": prefix}} for prefix in hidden]}})
    metadata = _metadata_filter(ctx)
    if metadata is not None:
        filters.append(metadata)
    return filters


class RelatedAccess:
    """Which related objects a caller may see by name, one batched check per type.

    One instance per request: each type is checked once for every id on the page, and the
    answer is remembered, so a page of fifty rows naming the same entity reads it once and
    a second call asks nothing. Entities need ``entities:read`` and must still exist; a
    trashed one also needs ``entities:restore`` (Trash is that permission's view), and a
    purging one is never named. Assets need ``assets:read``: the Asset Service owns
    per-asset authorization and exposes no batch check to this domain, so the coarse
    permission is the strongest test available here, and a denied or unknown id is a
    placeholder either way.
    """

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._entity_names: dict[str, str | None] = {}
        self._assets_visible: bool | None = None

    def entity_names(self, entity_ids: set[str]) -> dict[str, str | None]:
        """``{id: name}`` for readable entities, ``{id: None}`` for the rest."""
        missing = sorted(entity_ids - self._entity_names.keys())
        if missing:
            can_read = bool(self._ctx.has_permission("entities:read"))
            can_see_trash = bool(self._ctx.has_permission("entities:restore"))
            found = _repository.batch_get(self._ctx.tenant_id, missing) if can_read else {}
            for entity_id in missing:
                core = found.get(entity_id)
                status = (core or {}).get("status")
                visible = core is not None and (
                    status != "purging" and (status != "deleted" or can_see_trash)
                )
                self._entity_names[entity_id] = str(core.get("name") or "") if visible else None
        return {entity_id: self._entity_names[entity_id] for entity_id in entity_ids}

    def may_read_assets(self) -> bool:
        if self._assets_visible is None:
            self._assets_visible = bool(self._ctx.has_permission("assets:read"))
        return self._assets_visible


def _resolve_related(access: RelatedAccess, rows: list[dict[str, Any]]) -> None:
    """Name related entities the caller may see; replace the rest with placeholders.

    One batched read per page, through *access*. Related assets are shown by id only to
    a caller who may read assets.
    """
    entity_ids = {
        r["id"] for row in rows for r in row.get("related") or [] if r.get("kind") == "entity"
    }
    names = access.entity_names(entity_ids) if entity_ids else {}
    may_read_assets = access.may_read_assets()
    for row in rows:
        resolved = []
        for ref in row.get("related") or []:
            if ref.get("kind") == "entity":
                name = names.get(ref["id"])
                if name is None:
                    resolved.append(
                        {
                            "kind": "entity",
                            "placeholder": True,
                            **({"role": ref["role"]} if ref.get("role") else {}),
                        }
                    )
                else:
                    resolved.append({**ref, "name": name})
            elif ref.get("kind") == "asset" and not may_read_assets:
                resolved.append(
                    {
                        "kind": "asset",
                        "placeholder": True,
                        **({"role": ref["role"]} if ref.get("role") else {}),
                    }
                )
            else:
                resolved.append(ref)
        if resolved:
            row["related"] = resolved
        row.pop("relatedIds", None)
        row.pop("tenantId", None)
        row.pop("actorType", None)


def _group_summaries(aggs: dict[str, Any]) -> dict[str, Any]:
    def buckets(name: str, key: str) -> list[dict[str, Any]]:
        return [
            {key: b["key"], "count": int(b["doc_count"])}
            for b in (aggs.get(name) or {}).get("buckets") or []
        ]

    return {
        "total": int(aggs.get("total") or 0),
        "runs": buckets("by_run", "runId"),
        "batches": buckets("by_batch", "batchId"),
        "operations": buckets("by_operation", "operationId"),
        "kinds": buckets("by_kind", "kind"),
    }


@app.get("/entities/<entity_id>/activity")
@tracer.capture_method
def list_entity_activity(entity_id: str):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    unknown = sorted(set(params) - _RECOGNISED)
    if unknown:
        raise BadRequestError(f"unrecognised query parameter(s): {', '.join(unknown)}")
    if _repository.get(ctx.tenant_id, entity_id, with_metadata=False) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    try:
        page_size = max(1, min(int(params.get("pageSize", _DEFAULT_PAGE_SIZE)), _MAX_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = _DEFAULT_PAGE_SIZE

    filters = _query_filters(params)
    permission_filters = _permission_filters(ctx)
    binding = {
        "r": "activity",
        "t": ctx.tenant_id,
        "u": str(ctx.user_id or ""),
        "e": entity_id,
        "f": {k: v for k, v in sorted(params.items()) if k not in ("cursor", "pageSize")},
        # A permission change invalidates old cursors rather than shifting pages.
        "p": sorted(str(x) for x in permission_filters),
    }
    try:
        search_after = decode_cursor(params.get("cursor"), binding=binding)
    except CursorError as exc:
        raise BadRequestError("invalid cursor") from exc

    try:
        rows, next_after, aggs = search_activity(
            ctx.tenant_id,
            entity_id,
            filters=[*filters, *permission_filters],
            size=page_size,
            search_after=search_after,
        )
    except ActivityIndexError as exc:
        raise ActivityUnavailableError() from exc

    _resolve_related(RelatedAccess(ctx), rows)
    return json_response(
        {
            "entityId": entity_id,
            "items": rows,
            "groupSummaries": _group_summaries(aggs),
            "nextCursor": encode_cursor(next_after, binding=binding),
        }
    )
