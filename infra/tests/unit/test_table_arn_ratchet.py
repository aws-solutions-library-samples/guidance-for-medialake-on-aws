"""A ratchet on DynamoDB table ARNs built from a table name.

The owner rule: a domain never reads or writes another domain's table; it goes
through the owner's API or its events. Building ``arn:aws:dynamodb:...:table/{name}``
by hand in a stack is how a grant on someone else's table is usually written (both
the uploads → connectors and connectors → config reads were), so every such ARN is
pinned here. A new one fails this test: call the owning domain's API instead, or, for
the stack's own table, grant through the table construct.

``KNOWN`` is debt, not approval, except entries whose comment records an owner-approved
exception and its reason. Remove an entry when its grant goes; never add one without the
owner's agreement.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_ARN = re.compile(r"arn:aws:dynamodb:[^\"']*:table/\{([^}]+)\}")

KNOWN: set[tuple[str, str]] = {
    ("constructs/domain/deprovision.py", "table"),
    ("constructs/domain/index_service.py", "props.config_table_name"),
    ("constructs/domain/index_service.py", "self._props.config_table_name"),
    ("constructs/domain/permissions_service.py", "self._props.users_table_name"),
    ("constructs/domain/permissions_service.py", "self._teams_table_name()"),
    ("constructs/domain/teams_service.py", "self._users_table_name()"),
    ("stacks/api_stack.py", "agents_table_name"),
    ("stacks/api_stack.py", "assets_table_name"),
    # Not debt for the authorizer's read of ``collections.tenant_wide_grants_enabled`` (owner
    # decision, 2026-12-08: authorizer-path direct lookups are accepted): the custom authorizer
    # reads the tenant's config row (GetItem, 60 s cache) because a Tenants API round trip
    # cannot sit inside an authorizer decision. The WebSocket subscribe check and revocation
    # worker (``websocket_transport_stack.py``, granted through the table construct, so not
    # matched by this pattern) read it for the same reason, under the same decision. The
    # Collections API does NOT: it reads the setting through ``GET /tenants/{id}/settings``.
    ("stacks/api_stack.py", "config_table_name"),
    # Not debt: the authorizer-path exception recorded in the decision record
    # collection-access-through-auth-projection. The authorizer decides from Auth's
    # projection and reads the Collections table with one ``GetItem`` (no Query, Scan, index
    # or write) only while the projection has no row for a collection that was just created.
    # ``test_imported_table_encryption`` pins the action list.
    ("stacks/api_stack.py", "collections_table_name"),
    # Authorizer-path lookups for "who a pipeline node's collections call acts as" (design
    # record specs/pipeline-run-as, approved 2026-12-14, under the 2026-12-08 decision above
    # that authorizer-path direct lookups are accepted). Two ``GetItem`` point reads with an
    # attribute allow-list each, no Query, Scan, index or write: the run's record (its
    # pipeline, status and who started it) and Teams' per-member row (the person's team ids,
    # the same row the token's ``custom:teams`` claim is built from). A Pipelines or Teams API
    # round trip cannot sit inside an authorizer decision.
    ("stacks/api_stack.py", "executions_table_name"),
    ("stacks/api_stack.py", "permissions_table_name"),
    ("stacks/api_stack.py", "pipelines_table_name"),
    # See ``executions_table_name`` above: the same approved authorizer-path lookup.
    ("stacks/api_stack.py", "teams_table_name"),
    ("stacks/api_stack.py", "upload_aliases_table_name"),
    ("stacks/api_stack.py", "users_table_name"),
    ("stacks/asset_service_stack.py", "reviews_table_name"),
    ("stacks/auth_api_service_stack.py", "api_keys_table_name"),
    ("stacks/auth_stack.py", "permissions_table_name"),
    ("stacks/auth_stack.py", "teams_table_name"),
    ("stacks/auth_stack.py", "tenants_table_name"),
    ("stacks/auth_stack.py", "users_table_name"),
    ("stacks/config_service_stack.py", "users_table_name"),
    ("stacks/notifications_api_service_stack.py", "self._notifications_table_name"),
    ("stacks/notifications_api_service_stack.py", "self._users_table_name"),
    ("stacks/pipelines_service_stack.py", "nodes_table_name"),
    ("stacks/pipelines_service_stack.py", "permissions_table_name"),
    ("stacks/pipelines_service_stack.py", "props.resource_prefix"),
    ("stacks/review_service_stack.py", "assets_table_name"),
    # Not debt: an owner-approved exception (2026-11-21). Search reads the intent router's
    # Deployment from models-runtime (GetItem/Query on endpoint-index) so it routes only to a ready router on the granted alias. The read
    # sits on the search query path inside an 8 s router budget, so it stays a direct
    # DynamoDB read (cached 60 s per environment) rather than a Models API round trip.
    ("stacks/search_service_stack.py", "table_name"),
    ("stacks/tenants_service_stack.py", "self._config_table_name"),
    ("stacks/tenants_service_stack.py", "self._permissions_table_name"),
    ("stacks/tenants_service_stack.py", "self._teams_table_name"),
    ("stacks/tenants_service_stack.py", "self._users_table_name"),
    ("stacks/users_service_stack.py", "config_table_name"),
}


def _found() -> set[tuple[str, str]]:
    found = set()
    for folder in ("stacks", "constructs"):
        for path in (ROOT / folder).rglob("*.py"):
            for match in _ARN.finditer(path.read_text()):
                found.add((str(path.relative_to(ROOT)), match.group(1)))
    return found


def test_no_new_table_arn_is_built_by_name():
    new = sorted(_found() - KNOWN)
    assert not new, (
        "New hand-built DynamoDB table ARNs. Another domain's table is read through "
        f"its API or events, never granted directly: {new}"
    )


def test_the_ratchet_only_tightens():
    gone = sorted(KNOWN - _found())
    assert not gone, f"These grants are gone; remove them from KNOWN: {gone}"


def test_the_fixed_owner_rule_violations_stay_fixed():
    stacks = ROOT / "stacks"
    assert "CONNECTOR_TABLE" not in (stacks / "uploads_service_stack.py").read_text()
    connector_stack = (stacks / "connector_service_stack.py").read_text()
    assert '"CONFIG_TABLE"' not in connector_stack
    assert 'table_name(\n            "config"' not in connector_stack


def test_collections_reads_tenant_settings_through_the_tenants_api():
    """Owner decision (2026-12-08): only the authorizer-path readers (authorizer, WebSocket
    subscribe check and revocation) read the tenant config row directly. The Collections
    service stack never names the config table."""
    text = (ROOT / "stacks" / "collections_service_stack.py").read_text()
    assert '"config"' not in text
    assert "TENANTS_TABLE_NAME" not in text
