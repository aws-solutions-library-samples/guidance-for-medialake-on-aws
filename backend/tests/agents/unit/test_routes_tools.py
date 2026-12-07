"""GET /agents/tools answers the agents API ToolDefinitionList from the Fabric catalogue."""

from __future__ import annotations

import c1_schemas


def _seed_tool(table, tool_id, *, owner="platform", server="medialake-api", status="active"):
    from shared_utilities.tenant_keys import registry_keys

    pk, sk = registry_keys(owner, "tools", tool_id)
    table.put_item(
        Item={
            "PK": pk,
            "SK": sk,
            "record_type": "fabric_tool",
            "tool_id": tool_id,
            "version": "1",
            "server_id": server,
            "source_name": tool_id.split("___")[-1],
            "gateway_tool_name": tool_id,
            "description": "d",
            "effect_class": "read",
            "approval_need": "never",
            "recorded_effect_class": "read",
            "recorded_approval_need": "never",
            "status": status,
        }
    )


def test_lists_the_platform_catalogue(invoke, agents_backend, claims):
    _seed_tool(agents_backend, "medialake-api___get_asset")
    _seed_tool(agents_backend, "medialake-api___search_assets")

    resp = invoke("GET", "/agents/tools", claims=claims(tenant="t-1", user="u-1"))

    assert resp["statusCode"] == 200, resp
    data = resp["body"]["data"]
    assert [t["id"] for t in data["items"]] == [
        "medialake-api___get_asset",
        "medialake-api___search_assets",
    ]
    for item in data["items"]:
        c1_schemas.validate("ToolDefinition", item)
    assert data["items"][0]["name"] == "get_asset"


def test_filters_by_server_and_status(invoke, agents_backend, claims):
    _seed_tool(agents_backend, "medialake-api___get_asset")
    _seed_tool(agents_backend, "s-x___ping", server="s-x")
    _seed_tool(agents_backend, "medialake-api___old", status="retired")

    resp = invoke(
        "GET",
        "/agents/tools",
        claims=claims(tenant="t-1", user="u-1"),
        query={"serverId": "medialake-api", "status": "active"},
    )

    assert [t["id"] for t in resp["body"]["data"]["items"]] == ["medialake-api___get_asset"]


def test_retired_and_quarantined_tools_are_left_out_unless_asked(invoke, agents_backend, claims):
    """The pickers would list retired tools; the default is the usable ones."""
    _seed_tool(agents_backend, "medialake-api___get_asset")
    _seed_tool(agents_backend, "s-x___ping", server="s-x", status="retired")
    _seed_tool(agents_backend, "s-x___pong", server="s-x", status="quarantined")
    who = claims(tenant="t-1", user="u-1")

    default = invoke("GET", "/agents/tools", claims=who)
    every = invoke("GET", "/agents/tools", claims=who, query={"status": "all"})
    retired = invoke("GET", "/agents/tools", claims=who, query={"status": "retired"})

    ids = lambda r: [t["id"] for t in r["body"]["data"]["items"]]  # noqa: E731
    assert ids(default) == ["medialake-api___get_asset"]
    assert ids(every) == ["medialake-api___get_asset", "s-x___ping", "s-x___pong"]
    assert ids(retired) == ["s-x___ping"]


def test_an_unknown_status_is_refused(invoke, agents_backend, claims):
    resp = invoke(
        "GET", "/agents/tools", claims=claims(tenant="t-1", user="u-1"), query={"status": "gone"}
    )
    assert resp["statusCode"] == 422, resp
    assert resp["body"]["error"]["code"] == "UNPROCESSABLE_ENTITY"


def test_another_tenants_tools_are_not_listed(invoke, agents_backend, claims):
    _seed_tool(agents_backend, "s-y___secret", owner="t-2", server="s-y")

    resp = invoke("GET", "/agents/tools", claims=claims(tenant="t-1", user="u-1"))

    assert resp["body"]["data"]["items"] == []


def test_interface_overlay_round_trip(invoke, agents_backend, claims):
    """The overlay keeps today's record and checks skills on the Fabric registry."""
    from domain.models import FabricSkill, FabricSkillStatus, OwnerScope
    from infra.fabric_repositories import SkillRegistryRepository

    SkillRegistryRepository(agents_backend.name, tenant_id="platform").put_skill(
        FabricSkill(
            skill_id="asset-discovery",
            owner_scope=OwnerScope.PLATFORM,
            owner_id="platform",
            tenant_id="platform",
            name="asset-discovery",
            status=FabricSkillStatus.ACTIVE,
            seeded=True,
        )
    )
    c = claims(tenant="t-1", user="u-1")

    put = invoke(
        "POST",
        "/agents/interface-agent/overlay",
        claims=c,
        body={"addSkillIds": ["asset-discovery"]},
    )
    assert put["statusCode"] == 200, put
    got = invoke("GET", "/agents/interface-agent/overlay", claims=c)
    assert got["body"]["data"]["skillIds"] == ["asset-discovery"]

    bad = invoke(
        "POST", "/agents/interface-agent/overlay", claims=c, body={"addSkillIds": ["ghost"]}
    )
    assert bad["statusCode"] in (400, 422), bad
