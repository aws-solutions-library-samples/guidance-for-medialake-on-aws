"""OpenSearch adapter for audit events."""

import os

from domain.exceptions import FgacDenialError, OpenSearchError
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

from models import AuditQueryRequest

AUDIT_LOGS_READ_ALIAS = os.environ.get("AUDIT_LOGS_READ_ALIAS", "audit-logs-read")


def _get_client():
    from opensearch_client import get_client

    return get_client()


def search_audit_events(query: AuditQueryRequest) -> dict:
    """Search audit events in OpenSearch (FGAC-scoped + filterable).

    Scope (mutually exclusive):
    * tenant scope — ``tenant_id`` present → hard tenant term (a tenant admin
      cannot see another tenant's records; enforced at the route via context).
    * platform scope — ``platform_scope=True`` and no ``tenant_id`` → NO tenant
      term (cross-tenant); a platform admin may still narrow to one tenant by
      passing ``tenant_id``.

    Filters: event type, actor (``performed_by``), severity, and time range.
    """
    must: list[dict] = []
    # Every field below is mapped as `keyword` in AUDIT_LOGS_TEMPLATE_BODY, which is
    # ALREADY the exact-match form — there is no `.keyword` sub-field to address. A
    # `.keyword` suffix here does not error, it just matches nothing, and because the
    # tenant term is mandatory for a tenant-scoped caller that made EVERY audit query
    # return zero results. (The `.keyword` idiom is correct only for `text` fields
    # carrying an explicit multi-field, as `title` does on the assets index.)
    if query.tenant_id:
        must.append({"term": {"tenant_id": query.tenant_id}})
    elif not query.platform_scope:
        # No tenant AND not platform scope → nothing is in scope. Guard against a
        # scope-less query silently returning every tenant's records.
        raise FgacDenialError("audit query requires a tenant scope or platform authority")
    if query.event_type:
        must.append({"term": {"detail_type": query.event_type}})
    if query.actor:
        must.append({"term": {"performed_by": query.actor}})
    if query.severity:
        must.append({"term": {"severity": query.severity}})
    if query.created_after or query.created_before:
        range_filter: dict = {}
        if query.created_after:
            range_filter["gte"] = query.created_after
        if query.created_before:
            range_filter["lte"] = query.created_before
        must.append({"range": {"timestamp": range_filter}})

    body = {
        "query": {"bool": {"must": must}},
        "size": query.page_size,
        "sort": [{"timestamp": {"order": "desc", "unmapped_type": "date"}}],
    }
    if query.cursor:
        body["search_after"] = [query.cursor]

    try:
        resp = _get_client().search(index=AUDIT_LOGS_READ_ALIAS, body=body)
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e

    hits = resp.get("hits", {}).get("hits", [])
    items = [h["_source"] for h in hits]
    next_cursor = hits[-1]["sort"][0] if hits else None
    return {"items": items, "next_cursor": next_cursor}
