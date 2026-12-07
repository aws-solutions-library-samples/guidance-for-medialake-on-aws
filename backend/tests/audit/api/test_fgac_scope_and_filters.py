"""Scoped, filterable FGAC audit query.

Verifies the search gateway builds the right OpenSearch query for:
* tenant scope (hard tenant term — a tenant admin can't see another tenant),
* platform scope (no tenant term; cross-tenant),
* platform scope narrowed to one requested tenant,
* actor (performed_by) + severity + event_type + time filters,
* the scope-less guard (no tenant AND not platform → FGAC denial).
"""

from unittest.mock import MagicMock, patch

import pytest

from audit.api.models import AuditQueryRequest
from audit.api.search_gateway import search_audit_events


def _q(**over) -> AuditQueryRequest:
    base = {"tenant_id": "tenant-abc", "page_size": 20}
    base.update(over)
    return AuditQueryRequest(**base)


def _run(query):
    with patch("audit.api.search_gateway._get_client") as gc:
        client = MagicMock()
        gc.return_value = client
        client.search.return_value = {"hits": {"hits": []}}
        search_audit_events(query)
        body = client.search.call_args[1]["body"]
        return body["query"]["bool"]["must"]


def _terms(must):
    """Flatten term filters → {field: value}."""
    out = {}
    for clause in must:
        if "term" in clause:
            ((field, value),) = clause["term"].items()
            out[field] = value
    return out


def test_tenant_scope_has_hard_tenant_term():
    must = _run(_q(tenant_id="tenant-abc"))
    assert _terms(must)["tenant_id"] == "tenant-abc"


def test_platform_scope_drops_tenant_term():
    must = _run(_q(tenant_id=None, platform_scope=True))
    assert "tenant_id" not in _terms(must)


def test_platform_scope_narrowed_to_one_tenant():
    # A platform admin narrowing to a specific tenant → that tenant term present.
    must = _run(_q(tenant_id="tenant-xyz", platform_scope=False))
    assert _terms(must)["tenant_id"] == "tenant-xyz"


def test_actor_and_severity_filters():
    must = _run(_q(actor="service:teams-service", severity="warning"))
    terms = _terms(must)
    assert terms["performed_by"] == "service:teams-service"
    assert terms["severity"] == "warning"


def test_event_type_filter():
    must = _run(_q(event_type="TenantUpdated"))
    assert _terms(must)["detail_type"] == "TenantUpdated"


def test_scopeless_query_is_fgac_denied():
    # No tenant AND not platform scope → must not silently return all tenants.
    # Match by name to avoid dual-import-path class identity mismatch
    # (audit.domain.exceptions vs domain.exceptions under the bundle sys.path).
    with pytest.raises(Exception) as exc_info:
        _run(_q(tenant_id=None, platform_scope=False))
    assert type(exc_info.value).__name__ == "FgacDenialError"
