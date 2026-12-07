"""ToolRegistry's AgentCore and Secrets Manager adapter.

Botocore ``Stubber`` pins every control-plane and Secrets Manager request the
adapter sends, so a changed parameter fails here. The runtime resource registry
is the real one on moto: each created resource lands there with the ``extra``
its sweeper delete needs, and a retire removes them in order.
"""

from __future__ import annotations

import hashlib
import json

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

TENANT = "t-acme"
GATEWAY = "gw-123"
ACCOUNT = "123456789012"
SECRET_NAME = "m2-dev-agents-cred-cp1"
SECRET_ARN = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{SECRET_NAME}-AbCdEf"
PROVIDER = "m2-dev-cp-cp1"
PROVIDER_ARN = f"arn:aws:bedrock-agentcore:us-east-1:{ACCOUNT}:token-vault/default/apikeycredentialprovider/{PROVIDER}"


def _profile(kind="api-key", **extra):
    from domain.models import CredentialProfile

    base = {
        "credential_profile_id": "cp1",
        "kind": kind,
        "credential_provider_name": PROVIDER,
        "credential_secret_name": SECRET_NAME,
        "owner_scope": "tenant",
        "owner_id": TENANT,
    }
    if kind == "api-key":
        base.update(api_key_header_name="Authorization", api_key_prefix="Bearer")
    else:
        base.update(
            provider="okta",
            client_id="client-1",
            discovery_url="https://login.example.com/.well-known/openid-configuration",
            scopes=["read"],
        )
    return CredentialProfile(**{**base, **extra})


def _server(**extra):
    from domain.models import McpServer

    return McpServer(
        server_id="srv-1",
        owner_scope="tenant",
        owner_id=TENANT,
        tenant_id=TENANT,
        display_name="Docs",
        endpoint="https://mcp.example.com/mcp",
        credential_profile_id="cp1",
        server_key="abcd2345",
        gateway_target_name="s-abcd2345",
        created_by="u-1",
        created_at="2026-11-01T00:00:00Z",
        **extra,
    )


def _target(status, reasons=None):
    """A valid GatewayTarget answer (the output shape needs a name and a config)."""
    answer = {
        "gatewayArn": "arn:gw",
        "targetId": "TGT1",
        "createdAt": "2026-11-01T00:00:00Z",
        "updatedAt": "2026-11-01T00:00:00Z",
        "status": status,
        "name": "s-abcd2345",
        "targetConfiguration": {"mcp": {"mcpServer": {"endpoint": "https://mcp.example.com/mcp"}}},
        "credentialProviderConfigurations": [{"credentialProviderType": "API_KEY"}],
    }
    if reasons:
        answer["statusReasons"] = reasons
    return answer


@pytest.fixture
def adapter(aws):
    from infra.toolregistry_agentcore import ToolRegistryAgentCore

    from shared_utilities.runtime_registry import RuntimeResourceRegistry

    control = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
    secrets = boto3.client("secretsmanager", region_name="us-east-1")
    registry = RuntimeResourceRegistry(table=aws["agents_table"])
    built = ToolRegistryAgentCore(
        tenant_id=TENANT,
        gateway_id=GATEWAY,
        gateway_url="https://gw.example.com/mcp",
        control=control,
        secrets=secrets,
        registry=registry,
        account_id=ACCOUNT,
        region="us-east-1",
        sleep=lambda _s: None,
    )
    with Stubber(control) as c, Stubber(secrets) as s:
        yield built, c, s, aws["agents_table"]


def _registered(table):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}")
        & Key("SK").begins_with("RESOURCE#agents#")
    )["Items"]
    return {(r["resource_type"], r["physical_id"]): r for r in rows}


def _stub_secret(s):
    s.add_response(
        "create_secret",
        {"ARN": SECRET_ARN, "Name": SECRET_NAME},
        {"Name": SECRET_NAME, "SecretString": json.dumps({"value": "k-123"})},
    )
    s.add_response(
        "put_resource_policy", {"ARN": SECRET_ARN}, {"SecretId": SECRET_ARN, "ResourcePolicy": ANY}
    )


def test_create_target_provider_secret(adapter):
    built, c, s, _ = adapter
    _stub_secret(s)
    c.add_response(
        "create_api_key_credential_provider",
        {
            "name": PROVIDER,
            "credentialProviderArn": PROVIDER_ARN,
            "apiKeySecretArn": {"secretArn": SECRET_ARN},
        },
        {
            "name": PROVIDER,
            "apiKeySecretSource": "EXTERNAL",
            "apiKeySecretConfig": {"secretId": SECRET_ARN, "jsonKey": "value"},
        },
    )
    c.add_response(
        "create_gateway_target",
        _target("CREATING"),
        {
            "gatewayIdentifier": GATEWAY,
            "name": "s-abcd2345",
            "description": "MCP server srv-1",
            "clientToken": hashlib.sha256(b"target#srv-1").hexdigest(),
            "targetConfiguration": {
                "mcp": {"mcpServer": {"endpoint": "https://mcp.example.com/mcp"}}
            },
            # Exactly Idempotency-Key, nothing else.
            "metadataConfiguration": {"allowedRequestHeaders": ["Idempotency-Key"]},
            "credentialProviderConfigurations": [
                {
                    "credentialProviderType": "API_KEY",
                    "credentialProvider": {
                        "apiKeyCredentialProvider": {
                            "providerArn": PROVIDER_ARN,
                            "credentialParameterName": "Authorization",
                            "credentialLocation": "HEADER",
                            "credentialPrefix": "Bearer",
                        }
                    },
                }
            ],
        },
    )
    for status in ("CREATING", "READY"):
        c.add_response(
            "get_gateway_target",
            _target(status),
            {"gatewayIdentifier": GATEWAY, "targetId": "TGT1"},
        )

    profile = _profile()
    arn = built.write_secret(profile, "k-123", server_id="srv-1")
    provider = built.create_provider(profile, secret_arn=arn, server_id="srv-1")
    target = built.create_target(_server(), profile, provider_arn=provider["arn"])

    assert (arn, provider, target) == (
        SECRET_ARN,
        {"arn": PROVIDER_ARN, "callbackUrl": None},
        "TGT1",
    )
    c.assert_no_pending_responses()
    s.assert_no_pending_responses()


def test_secret_policy_lets_only_agentcore_identity_read(adapter):
    built, _, s, _ = adapter
    s.add_response(
        "create_secret",
        {"ARN": SECRET_ARN, "Name": SECRET_NAME},
        {"Name": SECRET_NAME, "SecretString": ANY},
    )
    sent = {}
    s.add_response(
        "put_resource_policy", {"ARN": SECRET_ARN}, {"SecretId": SECRET_ARN, "ResourcePolicy": ANY}
    )
    built.secrets.meta.events.register(
        "provide-client-params.secrets-manager.PutResourcePolicy",
        lambda params, **_: sent.update(params),
    )
    built.write_secret(_profile(), "k-123", server_id="srv-1")
    (statement,) = json.loads(sent["ResourcePolicy"])["Statement"]
    # Secrets Manager refuses identity.bedrock-agentcore.amazonaws.com as an
    # unsupported service principal.
    assert statement["Principal"] == {"Service": "bedrock-agentcore.amazonaws.com"}
    assert statement["Action"] == "secretsmanager:GetSecretValue"
    assert statement["Condition"] == {"StringEquals": {"aws:SourceAccount": ACCOUNT}}


def test_retry_finds_the_existing_secret_and_never_reads_it(adapter):
    built, _, s, _ = adapter
    s.add_client_error("create_secret", service_error_code="ResourceExistsException")
    s.add_response(
        "describe_secret", {"ARN": SECRET_ARN, "Name": SECRET_NAME}, {"SecretId": SECRET_NAME}
    )
    s.add_response(
        "put_secret_value",
        {"ARN": SECRET_ARN},
        {"SecretId": SECRET_ARN, "SecretString": json.dumps({"value": "k-123"})},
    )
    s.add_response(
        "put_resource_policy", {"ARN": SECRET_ARN}, {"SecretId": SECRET_ARN, "ResourcePolicy": ANY}
    )
    assert built.write_secret(_profile(), "k-123", server_id="srv-1") == SECRET_ARN
    s.assert_no_pending_responses()  # no GetSecretValue was stubbed or sent


def test_oauth2_provider_stores_external_secret_and_returns_callback(adapter):
    built, c, _, _ = adapter
    c.add_response(
        "create_oauth2_credential_provider",
        {
            "name": PROVIDER,
            "credentialProviderArn": PROVIDER_ARN,
            "clientSecretArn": {"secretArn": SECRET_ARN},
            "callbackUrl": "https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/callback/x",
        },
        {
            "name": PROVIDER,
            "credentialProviderVendor": "CustomOauth2",
            "oauth2ProviderConfigInput": {
                "customOauth2ProviderConfig": {
                    "oauthDiscovery": {
                        "discoveryUrl": "https://login.example.com/.well-known/openid-configuration"
                    },
                    "clientId": "client-1",
                    "clientSecretSource": "EXTERNAL",
                    "clientSecretConfig": {"secretId": SECRET_ARN, "jsonKey": "value"},
                }
            },
        },
    )
    answer = built.create_provider(
        _profile("user-delegated"), secret_arn=SECRET_ARN, server_id="srv-1"
    )
    assert answer["callbackUrl"].endswith("/callback/x")


def test_registered_with_runtime_registry(adapter):
    built, c, s, table = adapter
    _stub_secret(s)
    c.add_response(
        "create_api_key_credential_provider",
        {
            "name": PROVIDER,
            "credentialProviderArn": PROVIDER_ARN,
            "apiKeySecretArn": {"secretArn": SECRET_ARN},
        },
        {"name": PROVIDER, "apiKeySecretSource": "EXTERNAL", "apiKeySecretConfig": ANY},
    )
    c.add_response(
        "create_gateway_target",
        _target("CREATING"),
        {
            "gatewayIdentifier": GATEWAY,
            "name": ANY,
            "description": ANY,
            "clientToken": ANY,
            "targetConfiguration": ANY,
            "metadataConfiguration": ANY,
            "credentialProviderConfigurations": ANY,
        },
    )
    profile = _profile()
    arn = built.write_secret(profile, "k-123", server_id="srv-1")
    provider = built.create_provider(profile, secret_arn=arn, server_id="srv-1")
    built.create_target(_server(), profile, provider_arn=provider["arn"], wait=False)

    rows = _registered(table)
    assert set(rows) == {
        ("secret", SECRET_NAME),
        ("credential_provider", PROVIDER),
        ("gateway_target", "TGT1"),
    }
    assert rows[("gateway_target", "TGT1")]["extra"] == {"gateway_id": GATEWAY}
    assert rows[("credential_provider", PROVIDER)]["extra"] == {"provider_kind": "api_key"}
    assert {r["parent_entity_id"] for r in rows.values()} == {"srv-1"}


def test_deregister_on_retire(adapter):
    built, c, s, table = adapter
    from shared_utilities.runtime_registry import ResourceType

    for rtype, pid, extra in (
        (ResourceType.GATEWAY_TARGET, "TGT0000001", {"gateway_id": GATEWAY}),
        (ResourceType.CREDENTIAL_PROVIDER, PROVIDER, {"provider_kind": "api_key"}),
        (ResourceType.SECRET, SECRET_NAME, {}),
    ):
        built.registry.register(
            tenant_id=TENANT, service="agents", resource_type=rtype, physical_id=pid, extra=extra
        )
    c.add_response(
        "delete_gateway_target",
        {"gatewayArn": "arn:gw", "targetId": "TGT0000001", "status": "DELETING"},
        {"gatewayIdentifier": GATEWAY, "targetId": "TGT0000001"},
    )
    c.add_response("delete_api_key_credential_provider", {}, {"name": PROVIDER})
    s.add_client_error("delete_secret", service_error_code="ResourceNotFoundException")

    done = built.teardown(
        [
            ("gateway_target", "TGT0000001"),
            ("credential_provider", PROVIDER),
            ("secret", SECRET_NAME),
        ],
        provider_kind="api-key",
    )
    assert done == ["gateway_target", "credential_provider", "secret"]
    c.assert_no_pending_responses()
    s.assert_no_pending_responses()
    assert _registered(table) == {}  # a gone secret is still deregistered


def test_a_failed_target_raises_with_its_reasons(adapter):
    from infra.toolregistry_agentcore import TargetNotReady

    built, c, _, _ = adapter
    c.add_response(
        "get_gateway_target",
        _target("FAILED", ["endpoint unreachable"]),
        {"gatewayIdentifier": GATEWAY, "targetId": "TGT1"},
    )
    with pytest.raises(TargetNotReady) as raised:
        built.wait_ready("TGT1")
    assert (raised.value.status, raised.value.reasons) == ("FAILED", ["endpoint unreachable"])


def test_list_target_tools_keeps_this_targets_tools(adapter, monkeypatch):
    built, *_ = adapter
    import requests

    class Answer:
        def __init__(self, body, session=None):
            self.text = json.dumps(body)
            self.headers = {
                "Content-Type": "application/json",
                **({"Mcp-Session-Id": session} if session else {}),
            }

        def raise_for_status(self):
            return None

    sent = []

    def post(url, headers, json, timeout):  # noqa: A002 — the requests keyword
        sent.append((json["method"], headers.get("Authorization"), headers.get("Mcp-Session-Id")))
        if json["method"] == "initialize":
            return Answer(
                {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}}, "sess-1"
            )
        return Answer(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "tools": [
                        {"name": "s-abcd2345___search", "description": "d", "inputSchema": {}},
                        {"name": "s-other___search"},
                        {"name": "medialake-api___list_assets"},
                    ]
                },
            }
        )

    monkeypatch.setattr(requests, "post", post)
    report = built.list_target_tools("s-abcd2345", "tok")
    assert report == {
        "protocolVersion": "2025-06-18",
        "tools": [{"name": "search", "description": "d", "inputSchema": {}}],
    }
    assert sent == [("initialize", "Bearer tok", None), ("tools/list", "Bearer tok", "sess-1")]


def test_client_errors_other_than_conflicts_propagate(adapter):
    built, c, _, _ = adapter
    c.add_client_error(
        "create_api_key_credential_provider", service_error_code="AccessDeniedException"
    )
    with pytest.raises(ClientError):
        built.create_provider(_profile(), secret_arn=SECRET_ARN, server_id="srv-1")


def test_teardown_finds_a_target_by_name_and_skips_a_missing_one(adapter):
    """A failed registration has no target id; retire passes the name."""
    built, c, _, table = adapter
    from shared_utilities.runtime_registry import ResourceType

    c.add_response(
        "list_gateway_targets",
        {
            "items": [
                {
                    "targetId": "TGT0000001",
                    "name": "s-abcd2345",
                    "status": "READY",
                    "createdAt": "2026-11-01T00:00:00Z",
                    "updatedAt": "2026-11-01T00:00:00Z",
                }
            ]
        },
        {"gatewayIdentifier": GATEWAY},
    )
    c.add_response(
        "delete_gateway_target",
        {"gatewayArn": "arn:gw", "targetId": "TGT0000001", "status": "DELETING"},
        {"gatewayIdentifier": GATEWAY, "targetId": "TGT0000001"},
    )
    c.add_response("list_gateway_targets", {"items": []}, {"gatewayIdentifier": GATEWAY})
    built.registry.register(
        tenant_id=TENANT,
        service="agents",
        resource_type=ResourceType.GATEWAY_TARGET,
        physical_id="TGT0000001",
        extra={"gateway_id": GATEWAY},
    )
    assert built.teardown([("gateway_target", "s-abcd2345")], provider_kind=None) == [
        "gateway_target"
    ]
    assert _registered(table) == {}
    # Nothing by that name any more: nothing to delete, and no error.
    assert built.teardown([("gateway_target", "s-abcd2345")], provider_kind=None) == [
        "gateway_target"
    ]
    c.assert_no_pending_responses()


def test_a_secret_is_registered_even_when_its_policy_call_fails(adapter):
    """Register right after the create, so a later failure leaves no orphan."""
    built, _, s, table = adapter
    s.add_response(
        "create_secret",
        {"ARN": SECRET_ARN, "Name": SECRET_NAME},
        {"Name": SECRET_NAME, "SecretString": ANY},
    )
    s.add_client_error("put_resource_policy", service_error_code="MalformedPolicyDocumentException")
    with pytest.raises(ClientError):
        built.write_secret(_profile(), "k-123", server_id="srv-1")
    assert set(_registered(table)) == {("secret", SECRET_NAME)}


def test_an_error_result_is_not_an_empty_inventory(adapter, monkeypatch):
    """An interceptor refusal answers isError; the scan must fail, not report 0 tools."""
    built, *_ = adapter
    import requests

    class Answer:
        def __init__(self, body):
            self.text = json.dumps(body)
            self.headers = {"Content-Type": "application/json"}

        def raise_for_status(self):
            return None

    def post(url, headers, json, timeout):  # noqa: A002
        if json["method"] == "initialize":
            return Answer({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}})
        return Answer(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"isError": True, "structuredContent": {"code": "RUN_NOT_OPEN"}},
            }
        )

    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(RuntimeError):
        built.list_target_tools("s-abcd2345", "tok")


def test_a_user_delegated_target_returns_to_the_landing_route(adapter, monkeypatch):
    """CreateGatewayTarget refuses AUTHORIZATION_CODE without a
    defaultReturnUrl ("Default return URL is required")."""
    built, c, _, _ = adapter
    monkeypatch.setenv("AGENTS_OAUTH_RETURN_URL", "https://ui.example.com/oauth/callback")
    c.add_response(
        "create_gateway_target",
        _target("CREATING"),
        {
            "gatewayIdentifier": GATEWAY,
            "name": ANY,
            "description": ANY,
            "clientToken": ANY,
            "targetConfiguration": ANY,
            "metadataConfiguration": ANY,
            "credentialProviderConfigurations": [
                {
                    "credentialProviderType": "OAUTH",
                    "credentialProvider": {
                        "oauthCredentialProvider": {
                            "providerArn": PROVIDER_ARN,
                            "scopes": ["read"],
                            "grantType": "AUTHORIZATION_CODE",
                            "defaultReturnUrl": "https://ui.example.com/oauth/callback",
                        }
                    },
                }
            ],
        },
    )
    built.create_target(
        _server(), _profile("user-delegated"), provider_arn=PROVIDER_ARN, wait=False
    )
    c.assert_no_pending_responses()
