"""The TAMS store preview routes are decided as ``create`` on ``Connector::"*"``.

Live-source the six ``media/tams/preview/...`` routes need
``connectors:create`` at the edge and declare ``RouteAuthSpec("Connector",
resource_param=None, cedar_action="create")``. ``resource_param=None`` binds the instance
``*``, so no Connector attribute row is fetched (the declared Connector spec reads the
upload allow-list row, which an integration id never names) and the resource's
``tenant_id`` is the principal's.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from models import AuthStrategy, Principal, PrincipalType  # noqa: E402
from route_permissions import (  # noqa: E402
    get_required_permission,
    get_route_auth,
)

INTEGRATION = "0b8f6a2e-1111-4222-8333-944445555666"
SOURCE = "aedfa17e-0000-4000-8000-000000000001"
FLOW = "087bd52b-0000-4000-8000-000000000001"
PREVIEW_PATHS = [
    f"media/tams/preview/{INTEGRATION}/sources",
    f"media/tams/preview/{INTEGRATION}/{SOURCE}/window",
    f"media/tams/preview/{INTEGRATION}/{SOURCE}/sources/{SOURCE}",
    f"media/tams/preview/{INTEGRATION}/{SOURCE}/flows",
    f"media/tams/preview/{INTEGRATION}/{SOURCE}/flows/{FLOW}",
    f"media/tams/preview/{INTEGRATION}/{SOURCE}/flows/{FLOW}/segments",
]


@pytest.mark.parametrize("path", PREVIEW_PATHS)
def test_a_preview_route_needs_connectors_create_and_binds_connector_star(path):
    assert get_required_permission("GET", path) == "connectors:create"
    declared = get_route_auth("GET", path)
    assert declared is not None
    spec, resource_id = declared
    assert (spec.resource_entity, spec.cedar_action, resource_id) == ("Connector", "create", "*")


@pytest.mark.parametrize(
    "path",
    [
        f"media/tams/preview/{INTEGRATION}",
        f"media/tams/preview/{INTEGRATION}/{SOURCE}",
        f"media/tams/preview/{INTEGRATION}/{SOURCE}/window/x",
    ],
)
def test_nothing_else_under_the_preview_is_routed(path):
    assert get_required_permission("GET", path) == "NOT_FOUND"


def test_the_per_asset_routes_still_decide_on_the_asset():
    declared = get_route_auth("GET", "media/tams/a-1/flows")
    assert declared is not None
    spec, resource_id = declared
    assert (spec.resource_entity, spec.cedar_action, resource_id) == ("Asset", "read", "a-1")


def test_connector_star_fetches_no_attributes():
    from resource_attributes import FetchStatus, resolve_declared_entity

    outcome = resolve_declared_entity(
        entity_type="Connector", resource_id="*", claim_tenant_id="tenant-1"
    )
    assert outcome.status == FetchStatus.NO_FETCH


def test_avp_is_asked_create_on_connector_star_in_the_principals_tenant(monkeypatch):
    avp = MagicMock()
    avp.is_authorized.return_value = {"decision": "ALLOW", "determiningPolicies": [], "errors": []}
    monkeypatch.setenv("AVP_POLICY_STORE_ID", "ps-1")
    with patch("avp_client.boto3.client", return_value=avp), patch("avp_client.DynamoDBCache"):
        from avp_client import AVPClient

        client = AVPClient()
        principal = Principal(
            principal_type=PrincipalType.USER,
            principal_id="user-1",
            tenant_id="tenant-1",
            permissions=["connectors:create"],
            auth_strategy=AuthStrategy.JWT,
        )
        spec, resource_id = get_route_auth("GET", PREVIEW_PATHS[1])
        action = f"{spec.resource_entity.lower()}:{spec.cedar_action}"
        decision = asyncio.run(
            client.is_authorized(principal, action, spec.resource_entity, resource_id, None)
        )
    assert decision.decision.value.upper() == "ALLOW"
    (call,) = avp.is_authorized.call_args_list
    kwargs = call.kwargs
    assert kwargs["action"]["actionId"] == "create"
    assert kwargs["resource"] == {"entityType": "MediaLake::Connector", "entityId": "*"}
    resources = [
        e
        for e in kwargs["entities"]["entityList"]
        if e["identifier"] == {"entityType": "MediaLake::Connector", "entityId": "*"}
    ]
    assert len(resources) == 1
    assert resources[0]["attributes"]["tenant_id"] == {"string": "tenant-1"}
