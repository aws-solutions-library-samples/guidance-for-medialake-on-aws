"""Scoped, filterable FGAC activity query.

Verifies the search gateway builds the right OpenSearch query for:
* tenant scope (hard tenant term — a tenant admin can't see another tenant),
* platform scope (no tenant term; cross-tenant),
* platform scope narrowed to one requested tenant,
* the semantic filters (actor/action/resource/severity/source) + time range,
* the server-side AuthorizationDecision exclusion (and its opt-in),
* the scope-less guard (no tenant AND not platform → FGAC denial).
"""

from unittest.mock import MagicMock, patch

import pytest

from audit.api.models import ActivityQueryRequest
from audit.api.search_gateway import search_activity_events


def _q(**over) -> ActivityQueryRequest:
    base = {"tenant_id": "tenant-abc", "page_size": 20}
    base.update(over)
    return ActivityQueryRequest(**base)


def _run(query):
    with patch("audit.api.search_gateway._get_client") as gc:
        client = MagicMock()
        gc.return_value = client
        client.search.return_value = {"hits": {"hits": []}}
        search_activity_events(query)
        body = client.search.call_args[1]["body"]
        return body["query"]["bool"]


def _terms(clauses):
    """Flatten term filters → {field: value}."""
    out = {}
    for clause in clauses:
        if "term" in clause:
            ((field, value),) = clause["term"].items()
            out[field] = value
    return out


def test_platform_scope_drops_tenant_term():
    bool_q = _run(_q(tenant_id=None, platform_scope=True))
    assert "tenant_id" not in _terms(bool_q["must"])


def test_platform_scope_narrowed_to_one_tenant():
    # A platform admin narrowing to a specific tenant → that tenant term present.
    bool_q = _run(_q(tenant_id="tenant-xyz", platform_scope=True))
    assert _terms(bool_q["must"])["tenant_id"] == "tenant-xyz"


def test_semantic_filters_each_term_on_their_bare_field():
    bool_q = _run(
        _q(
            actor_id="service:teams-service",
            actor_type="service",
            action_type="deleted",
            resource_type="team",
            resource_id="team-1",
            severity="warning",
            source="media-lake.teams",
        )
    )
    terms = _terms(bool_q["must"])
    assert terms["actor_id"] == "service:teams-service"
    assert terms["actor_type"] == "service"
    assert terms["action_type"] == "deleted"
    assert terms["resource_type"] == "team"
    assert terms["resource_id"] == "team-1"
    assert terms["severity"] == "warning"
    assert terms["source"] == "media-lake.teams"


def test_event_type_filter():
    bool_q = _run(_q(detail_type="TenantUpdated"))
    assert _terms(bool_q["must"])["detail_type"] == "TenantUpdated"


def test_free_text_matches_the_summary_field():
    bool_q = _run(_q(q="ann deleted team"))
    matches = [c for c in bool_q["must"] if "match" in c]
    assert matches == [{"match": {"summary": {"query": "ann deleted team", "operator": "and"}}}]


def test_auth_decisions_are_excluded_by_default():
    bool_q = _run(_q())
    assert {"term": {"detail_type": "AuthorizationDecision"}} in bool_q["must_not"]


def test_auth_decisions_opt_in_lifts_the_exclusion():
    bool_q = _run(_q(include_auth_decisions=True))
    assert bool_q["must_not"] == []


def test_time_range_filter():
    bool_q = _run(_q(created_after="2026-01-01", created_before="2026-02-01"))
    ranges = [c for c in bool_q["must"] if "range" in c]
    assert ranges == [{"range": {"timestamp": {"gte": "2026-01-01", "lte": "2026-02-01"}}}]


def test_scopeless_query_is_fgac_denied():
    # No tenant AND not platform scope → must not silently return all tenants.
    # Match by name to avoid dual-import-path class identity mismatch
    # (audit.domain.exceptions vs domain.exceptions under the bundle sys.path).
    with pytest.raises(Exception) as exc_info:
        _run(_q(tenant_id=None, platform_scope=False))
    assert type(exc_info.value).__name__ == "FgacDenialError"
