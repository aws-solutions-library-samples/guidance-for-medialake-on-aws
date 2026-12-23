"""The external public client and gateway."""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from constants import AgentsServiceConstants


@pytest.fixture(scope="module")
def auth_template():
    from tests.unit.test_auth_agents_clients import template  # noqa: PLC0415

    return template.__wrapped__()


@pytest.fixture(scope="module")
def agents_template():
    from tests.stacks.test_agents_service_hardening import template  # noqa: PLC0415

    return template.__wrapped__()


def _client(template: Template, name: str) -> dict:
    for res in template.find_resources("AWS::Cognito::UserPoolClient").values():
        if res["Properties"].get("ClientName", "").endswith(name):
            return res["Properties"]
    raise AssertionError(name)


def test_external_public_client_pkce(auth_template) -> None:
    props = _client(auth_template, "-external-mcp-client")
    assert props["GenerateSecret"] is False
    assert props["AllowedOAuthFlows"] == ["code"]
    assert props["CallbackURLs"] == list(AgentsServiceConstants.EXTERNAL_CLIENT_CALLBACK_URLS)
    assert props["AccessTokenValidity"] == 60 and props["RefreshTokenValidity"] == 10080
    assert props["TokenValidityUnits"]["RefreshToken"] == "minutes"


def test_external_gateway_target(agents_template) -> None:
    gateways = {
        r["Properties"]["Name"]: r
        for r in agents_template.find_resources("AWS::BedrockAgentCore::Gateway").values()
    }
    ext = gateways["mlake-dev-external-agents"]["Properties"]
    jwt = ext["AuthorizerConfiguration"]["CustomJWTAuthorizer"]
    # The external public client, joined with the MCP client families (merge 5).
    assert "Fn::Split" in json.dumps(jwt["AllowedClients"])
    assert "SearchType" not in ext["ProtocolConfiguration"]["Mcp"]
    targets = [
        t["Properties"]
        for t in agents_template.find_resources("AWS::BedrockAgentCore::GatewayTarget").values()
        if "ExternalAgentsGateway" in json.dumps(t["Properties"]["GatewayIdentifier"])
    ]
    (target,) = targets
    assert target["Name"] == "medialake-api"
    oauth = target["CredentialProviderConfigurations"][0]["CredentialProvider"][
        "OauthCredentialProvider"
    ]
    assert oauth["Scopes"] == ["mlake-dev-agents/external-gateway"]
    providers = [
        p["Properties"]["Name"]
        for p in agents_template.find_resources(
            "AWS::BedrockAgentCore::OAuth2CredentialProvider"
        ).values()
    ]
    assert "mlake-dev-agents-external-gateway" in providers


def test_rfc8414_document_conditional(monkeypatch) -> None:
    """The external gateway found code_challenge_methods_supported missing, so the UI deployment
    writes an RFC 8414 document; with no Cognito domain it writes none."""
    import sys
    import types

    from constructs.edge.automated_ui_deployment import AutomatedUIDeployment

    code = AutomatedUIDeployment._get_aws_exports_lambda_code(None)
    params = {
        "/pool": "us-east-1_abc",
        "/client": "c",
        "/idp": "i",
        "/domain": "x.auth.us-east-1.amazoncognito.com",
    }
    writes: dict[str, dict] = {}

    class Ssm:
        def get_parameter(self, Name):  # noqa: N803
            if Name not in params:
                raise KeyError(Name)
            return {"Parameter": {"Value": params[Name]}}

    class S3:
        def put_object(self, **kw):
            writes[kw["Key"]] = kw

    fake = types.ModuleType("boto3")
    fake.client = lambda name, **_: Ssm() if name == "ssm" else S3()
    monkeypatch.setitem(sys.modules, "boto3", fake)
    for k, v in {
        "SSM_USER_POOL_ID": "/pool",
        "SSM_USER_POOL_CLIENT_ID": "/client",
        "SSM_IDENTITY_POOL_ID": "/idp",
        "SSM_COGNITO_DOMAIN": "/domain",
        "BUCKET_NAME": "ui",
        "REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(k, v)
    scope: dict = {}
    exec(compile(code, "aws_exports", "exec"), scope)  # noqa: S102 — the generator's own source
    scope["handler"]({"RequestType": "Create"}, None)
    doc = json.loads(writes[".well-known/oauth-authorization-server"]["Body"])
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert doc["issuer"] == "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc"
    assert (
        doc["authorization_endpoint"]
        == "https://x.auth.us-east-1.amazoncognito.com/oauth2/authorize"
    )

    writes.clear()
    monkeypatch.setenv("SSM_COGNITO_DOMAIN", "")
    scope["handler"]({"RequestType": "Create"}, None)
    assert ".well-known/oauth-authorization-server" not in writes


def test_external_gateway_role_gets_its_workload_token(agents_template) -> None:
    """Live: the target's token fetch failed with AccessDenied on
    GetWorkloadAccessToken for the external gateway's own workload identity."""
    statements = [
        s
        for lid, p in agents_template.find_resources("AWS::IAM::Policy").items()
        if "ExternalGatewayRole" in lid
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    (stmt,) = [s for s in statements if s.get("Sid") == "OutboundWorkloadToken"]
    assert stmt["Action"] == "bedrock-agentcore:GetWorkloadAccessToken"
    assert any("external-agents-*" in json.dumps(r) for r in stmt["Resource"])


def test_external_spec_carries_the_three_agent_run_tools() -> None:
    """External-gateway tools: start_agent_run, get_agent_run, respond_to_agent_run (live,
    The shared spec listed none of them)."""
    from pathlib import Path

    from constructs.domain.agents_service import external_spec_text

    text = Path("../extensions/agents/interface-agent/gateway/medialake-openapi.json").read_text()
    doc = json.loads(external_spec_text(text))
    ops = {
        o["operationId"]: (m.upper(), p)
        for p, v in doc["paths"].items()
        for m, o in v.items()
        if isinstance(o, dict) and "operationId" in o
    }
    assert ops["start_agent_run"] == ("POST", "/agents/delegations")
    assert ops["get_agent_run"] == ("GET", "/agents/delegations/{delegationId}")
    assert ops["respond_to_agent_run"] == ("POST", "/agents/runs/{runId}/input")
    assert "delegate_to_capability" not in ops and "search_assets" in ops


def _gateway(template: Template, name: str) -> dict:
    for r in template.find_resources("AWS::BedrockAgentCore::Gateway").values():
        if r["Properties"]["Name"] == name:
            return r["Properties"]
    raise AssertionError(name)


def test_mcp_client_families_sign_in_to_the_external_gateway_only(agents_template) -> None:
    """Merge 5: the OAuth front's family clients reach Media
    Lake through the external gateway; the internal one stays runtime-only."""
    csv_param = [
        k
        for k, p in agents_template.to_json()["Parameters"].items()
        if "mcp/client-ids-csv" in json.dumps(p.get("Default", ""))
        or "client-ids-csv" in json.dumps(p.get("Default", ""))
    ]
    assert csv_param, "the family client ids are read from SSM"
    ext = _gateway(agents_template, "mlake-dev-external-agents")
    allowed = json.dumps(ext["AuthorizerConfiguration"]["CustomJWTAuthorizer"]["AllowedClients"])
    assert csv_param[0] in allowed
    internal = _gateway(agents_template, "mlake-dev-interface-agent-gw")
    allowed_internal = json.dumps(
        internal["AuthorizerConfiguration"]["CustomJWTAuthorizer"]["AllowedClients"]
    )
    assert csv_param[0] not in allowed_internal


def test_the_interceptor_knows_the_families_and_the_media_domain(agents_template) -> None:
    (env,) = [
        f["Properties"]["Environment"]["Variables"]
        for f in agents_template.find_resources("AWS::Lambda::Function").values()
        if "agents-gateway-interceptor" in json.dumps(f["Properties"].get("FunctionName"))
    ]
    assert "MCP_CLIENT_FAMILIES_JSON" in env
    assert env["MEDIA_DOMAIN_SSM_PARAM"] == "/mlake/dev/cloudfront-domain"


def test_mcp_on_the_ui_domain_fronts_the_external_gateway() -> None:
    """UIStack routes /mcp to the gateway whose URL it reads from SSM."""
    from pathlib import Path

    from constants import SSMPaths

    source = (
        Path(__file__).resolve().parents[2] / "stacks" / "user_interface_stack.py"
    ).read_text()
    assert "SSMPaths.agents_external_gateway_url(" in source
    assert "/agents/gateway-mcp-url" not in source
    assert SSMPaths.agents_external_gateway_url("p", "e").endswith("/external-gateway/mcp-url")


def test_the_external_target_forwards_the_client_family(agents_template) -> None:
    """The API issues the player's embed only to MCP clients (X-MCP-Client); the
    interceptor always writes it, so a client-sent value never survives (merge 5)."""
    (target,) = [
        t["Properties"]
        for t in agents_template.find_resources("AWS::BedrockAgentCore::GatewayTarget").values()
        if "ExternalAgentsGateway" in json.dumps(t["Properties"]["GatewayIdentifier"])
    ]
    headers = target["MetadataConfiguration"]["AllowedRequestHeaders"]
    assert headers == ["X-ML-Run-Id", "X-ML-Action-Id", "Idempotency-Key", "X-MCP-Client"]


def test_the_interceptor_ships_tool_annotations_as_a_current_file(agents_template) -> None:
    """Annotations ship beside the interceptor, not in its 4 KB environment."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    (env,) = [
        f["Properties"]["Environment"]["Variables"]
        for f in agents_template.find_resources("AWS::Lambda::Function").values()
        if "agents-gateway-interceptor" in json.dumps(f["Properties"].get("FunctionName"))
    ]
    assert "TOOL_ANNOTATIONS_JSON" not in env
    assert len(json.dumps(env)) < 3000, (
        "the interceptor's environment is close to Lambda's 4 KB cap"
    )
    check = subprocess.run(
        [sys.executable, str(root / "scripts/gen-tool-annotations.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stderr
    annotations = json.loads(
        (root / "backend/src/agents/workers/gateway_interceptor/tool_annotations.json").read_text()
    )
    assert annotations["get_playback"].startswith("ri") and "|" in annotations["get_playback"]
    assert annotations["remove_from_collection"].startswith("di")
    assert annotations["delete_pipeline"].startswith("di")


def test_the_player_ships_with_the_interceptor() -> None:
    from pathlib import Path

    worker = Path(__file__).resolve().parents[3] / "backend/src/agents/workers/gateway_interceptor"
    assert (worker / "player.html").is_file() and (worker / "mcp_apps.py").is_file()
    # The stream library the player plays a live-source asset's segments with, and its
    # license, travel in the same bundle (the interceptor serves the library as its own
    # UI resource, ui://media-lake/hls.min.js).
    assert (worker / "hls.min.js").is_file()
    assert (worker / "hls.min.js.LICENSE.txt").is_file()


def test_the_interceptor_is_kept_warm_and_the_gateways_invoke_it_warm(agents_template) -> None:
    """A cold interceptor took about 3 s, and Claude's first fetch of the inline player
    then ran past what it waits for ("There was a problem displaying content")."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    config = json.loads((root / "base-config.json").read_text())
    functions = config["infrastructure"]["lambda"]["provisioned_concurrency"]["functions"]
    assert functions["agents-gateway-interceptor"] == 1
    # Both gateways and their invoke grants take the alias that holds the warm
    # environment (the function itself when none is configured).
    source = (root / "constructs" / "domain" / "agents_service.py").read_text()
    assert "interceptor_target = interceptor.invocable" in source
    assert "arn=interceptor_fn.function_arn" not in source
    assert "interceptor_fn.grant_invoke(" not in source
    # With an alias in the template, every gateway names it.
    aliases = agents_template.find_resources("AWS::Lambda::Alias")
    interceptor_aliases = [
        k for k, a in aliases.items() if "GatewayInterceptorFn" in json.dumps(a["Properties"])
    ]
    for gateway in agents_template.find_resources("AWS::BedrockAgentCore::Gateway").values():
        arn = json.dumps(gateway["Properties"]["InterceptorConfigurations"])
        if interceptor_aliases:
            assert any(k in arn for k in interceptor_aliases)
