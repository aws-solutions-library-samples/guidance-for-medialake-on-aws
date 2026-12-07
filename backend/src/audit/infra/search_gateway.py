"""OpenSearch adapter for audit events."""

import os

from domain.exceptions import FgacDenialError, OpenSearchError
from domain.models import AuditQuery, AuditRecord
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

AUDIT_LOGS_WRITE_ALIAS = os.environ.get("AUDIT_LOGS_WRITE_ALIAS", "audit-logs-write")
AUDIT_LOGS_READ_ALIAS = os.environ.get("AUDIT_LOGS_READ_ALIAS", "audit-logs-read")


def _get_client():
    from opensearch_client import get_client

    return get_client()


def index_audit_event(record: AuditRecord) -> None:
    """Index an audit event into OpenSearch (idempotent by event_id)."""
    try:
        _get_client().index(
            index=AUDIT_LOGS_WRITE_ALIAS,
            id=record.event_id,
            body={
                "event_id": record.event_id,
                "tenant_id": record.tenant_id,
                "source": record.source,
                "detail_type": record.detail_type,
                "detail": record.detail,
                "timestamp": record.timestamp,
            },
        )
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e


def search_audit_events(query: AuditQuery) -> dict:
    """Search audit events in OpenSearch."""
    # `tenant_id` and `detail_type` are mapped as `keyword`, which is already the
    # exact-match form — there is no `.keyword` sub-field. Addressing one matches
    # nothing rather than erroring, so the mandatory tenant term made every query
    # return zero results. See backend/src/audit/api/search_gateway.py.
    must = [{"term": {"tenant_id": query.tenant_id}}]
    if query.event_type:
        must.append({"term": {"detail_type": query.event_type}})
    if query.start_time or query.end_time:
        range_filter: dict = {}
        if query.start_time:
            range_filter["gte"] = query.start_time
        if query.end_time:
            range_filter["lte"] = query.end_time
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


def delete_old_audit_events(_cutoff_timestamp: str) -> dict:
    """No-op: ISM policies now handle index lifecycle automatically.

    Retained for backward compatibility with callers that have not yet
    been updated. Returns an empty result dict.
    """
    return {}
