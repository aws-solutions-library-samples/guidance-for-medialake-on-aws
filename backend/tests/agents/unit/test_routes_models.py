"""Model profile routes (A12)."""

from __future__ import annotations

from c1_schemas import validate

OPERATOR = "platform.agents:manage"


def _post(invoke, claims, body, key="key-00000001"):
    return invoke(
        "POST", "/agents/models", claims=claims, body=body, headers={"Idempotency-Key": key}
    )


def test_model_crud_c1(invoke, agents_backend, claims):
    operator = claims(tenant="t-1", user="op", permissions=OPERATOR)
    created = _post(
        invoke,
        operator,
        {
            "displayName": "Sonnet",
            "providerModelId": "anthropic.claude-sonnet",
            "modalities": ["text"],
        },
    )
    assert created["statusCode"] == 201, created["body"]
    profile = created["body"]["data"]
    validate("ModelProfile", profile)
    assert profile["status"] == "active" and profile["chat"] is True
    assert profile["restrictedTenantCount"] == 0
    pid = profile["id"]

    patched = invoke(
        "PATCH", f"/agents/models/{pid}", claims=operator, body={"displayName": "Sonnet 5"}
    )
    assert patched["statusCode"] == 200
    validate("ModelProfile", patched["body"]["data"])
    assert patched["body"]["data"]["displayName"] == "Sonnet 5"

    assert invoke("DELETE", f"/agents/models/{pid}", claims=operator)["statusCode"] == 204
    retired = invoke("GET", f"/agents/models/{pid}", claims=operator)["body"]["data"]
    assert retired["status"] == "retired"
    # A retired profile is not changed again.
    assert (
        invoke("PATCH", f"/agents/models/{pid}", claims=operator, body={"chat": False})[
            "statusCode"
        ]
        == 422
    )


def test_writes_are_operator_only_BR2_10(invoke, agents_backend, claims):
    tenant_admin = claims(tenant="t-1", user="u-1", permissions="*:*")
    resp = _post(invoke, tenant_admin, {"displayName": "X", "providerModelId": "x"})
    assert resp["statusCode"] == 403


def test_restricted_count_is_for_operators_only_A12(invoke, agents_backend, claims):
    operator = claims(tenant="t-1", user="op", permissions=OPERATOR)
    _post(invoke, operator, {"displayName": "Sonnet", "providerModelId": "anthropic.claude-sonnet"})
    user = claims(tenant="t-1", user="u-1", permissions="agents:read")
    items = invoke("GET", "/agents/models", claims=user)["body"]["data"]["items"]
    assert items and all("restrictedTenantCount" not in i for i in items)
    for item in items:
        validate("ModelProfile", item)
    op_items = invoke("GET", "/agents/models", claims=operator)["body"]["data"]["items"]
    assert all("restrictedTenantCount" in i for i in op_items)


def test_an_unknown_profile_is_not_found(invoke, agents_backend, claims):
    operator = claims(tenant="t-1", user="op", permissions=OPERATOR)
    assert invoke("GET", "/agents/models/mp-none", claims=operator)["statusCode"] == 404
    assert (
        invoke("PATCH", "/agents/models/mp-none", claims=operator, body={"chat": False})[
            "statusCode"
        ]
        == 404
    )
