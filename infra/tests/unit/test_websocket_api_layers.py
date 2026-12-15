"""Regression test: WebSocket Lambdas must include the shared-utilities layer.

Without it the $connect / $disconnect / $default handlers crash at cold start
with ``Runtime.ImportModuleError: No module named 'shared_utilities'`` and the
WebSocket handshake returns HTTP 502.
"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_dynamodb as dynamodb

from constructs.edge.websocket_api import WebSocketApi, WebSocketApiProps

WS_HANDLERS = ["ws.handlers.connect", "ws.handlers.disconnect", "ws.handlers.default_handler"]


@pytest.fixture
def template():
    app = App()
    stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
    table = dynamodb.Table(
        stack,
        "NotifTable",
        partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
        sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
    )
    WebSocketApi(
        stack,
        "WebSocketApi",
        WebSocketApiProps(
            environment="dev",
            resource_prefix="ml2",
            notifications_table=table,
            cognito_user_pool_id="us-east-1_test",
        ),
    )
    return assertions.Template.from_stack(stack)


def _functions_by_handler(template, handler):
    return template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"Handler": handler}},
    )


@pytest.mark.parametrize("handler", WS_HANDLERS)
def test_ws_lambda_has_powertools_and_shared_utilities_layers(template, handler):
    fns = _functions_by_handler(template, handler)
    assert len(fns) == 1, f"expected exactly one {handler} function"
    props = next(iter(fns.values()))["Properties"]
    # Powertools + shared-utilities. The regression: shared-utilities was missing.
    assert len(props.get("Layers", [])) == 2, (
        f"{handler} must have both the powertools and shared-utilities layers"
    )


def test_shared_utilities_layer_resolved_from_ssm(template):
    params = template.to_json().get("Parameters", {})
    assert any("shared-utilities" in str(p.get("Default", "")) for p in params.values()), (
        "expected an SSM parameter resolving the shared-utilities layer ARN"
    )


def test_ws_authorizer_cryptographically_verifies_the_token(template):
    """The $connect authorizer MUST verify the RS256 signature against the pool
    JWKS — not merely base64-decode the payload. An unverified decode lets anyone
    who knows the public pool id + region forge a token for any user/tenant.
    """
    fns = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"Handler": "index.handler"}},
    )
    assert len(fns) == 1, "expected exactly one WebSocket authorizer function"
    props = next(iter(fns.values()))["Properties"]
    code = props.get("Code", {}).get("ZipFile", "")
    assert "verify_signature" in code and "PyJWKClient" in code, (
        "authorizer must verify the JWT signature against the pool JWKS"
    )
    assert "without verification" not in code, (
        "authorizer must not use the old unverified base64-decode path"
    )
    # PyJWT + cryptography come from the attached authorizer-deps layer.
    assert len(props.get("Layers", [])) == 1, (
        "authorizer must attach the authorizer-deps layer (PyJWT + cryptography)"
    )


def _authorizer_module(template, claims):
    """Run the inline authorizer with PyJWT stubbed to return ``claims``."""
    import sys
    import types

    fns = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": "index.handler"}}
    )
    code = next(iter(fns.values()))["Properties"]["Code"]["ZipFile"]

    fake_jwt = types.ModuleType("jwt")
    fake_jwt.get_unverified_header = lambda _token: {"alg": "RS256", "kid": "k1"}
    fake_jwt.decode = lambda *_a, **_k: dict(claims)

    class _Key:
        key = "public-key"

    class _JWKClient:
        def __init__(self, *_a, **_k):
            pass

        def get_signing_key_from_jwt(self, _token):
            return _Key()

    fake_jwt.PyJWKClient = _JWKClient
    namespace: dict = {}
    saved = sys.modules.get("jwt")
    sys.modules["jwt"] = fake_jwt
    try:
        import os

        os.environ.setdefault("COGNITO_USER_POOL_ID", "us-east-1_test")
        os.environ.setdefault("COGNITO_REGION", "us-east-1")
        exec(compile(code, "ws_authorizer", "exec"), namespace)  # noqa: S102 - our own template code
    finally:
        if saved is None:
            sys.modules.pop("jwt", None)
        else:
            sys.modules["jwt"] = saved
    return namespace


_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/dev/$connect"


def test_ws_authorizer_accepts_an_access_token(template):
    mod = _authorizer_module(
        template, {"token_use": "access", "sub": "u-1", "custom:tenant_id": "acme"}
    )
    policy = mod["handler"]({"methodArn": _ARN, "queryStringParameters": {"token": "t"}}, None)
    assert policy["policyDocument"]["Statement"][0]["Effect"] == "Allow"
    assert policy["context"]["tenantId"] == "acme"


def test_ws_authorizer_rejects_an_id_token(template):
    """Same rule as the REST authorizer: an ID token is not a bearer credential."""
    mod = _authorizer_module(
        template, {"token_use": "id", "sub": "u-1", "custom:tenant_id": "acme"}
    )
    with pytest.raises(Exception, match="Unauthorized"):
        mod["handler"]({"methodArn": _ARN, "queryStringParameters": {"token": "t"}}, None)


def _run_authorizer(monkeypatch, claims):
    """Execute the inline authorizer code with a stubbed token verifier."""
    import sys
    import types

    jwt_stub = types.ModuleType("jwt")
    jwt_stub.get_unverified_header = lambda _t: {}
    jwt_stub.decode = lambda *_a, **_k: {}
    jwt_stub.PyJWKClient = lambda *_a, **_k: object()
    monkeypatch.setitem(sys.modules, "jwt", jwt_stub)
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setenv("COGNITO_REGION", "us-east-1")

    namespace: dict = {}
    exec(WebSocketApi._get_authorizer_code(None), namespace)  # noqa: S102 - the code under test
    namespace["_verify"] = lambda _token: claims
    return namespace["handler"](
        {
            "methodArn": "arn:aws:execute-api:us-east-1:123456789012:abc/dev/$connect",
            "queryStringParameters": {"token": "t"},
        },
        None,
    )


def test_ws_authorizer_context_carries_the_verified_teams_claim(monkeypatch):
    """The collections subscribe check needs the user's team ids for team access."""
    policy = _run_authorizer(
        monkeypatch,
        {
            "sub": "user-1",
            "email": "user@example.com",
            "custom:tenant_id": "tenant-1",
            "custom:teams": "team-a,team-b",
        },
    )
    assert policy["context"] == {
        "userId": "user-1",
        "email": "user@example.com",
        "tenantId": "tenant-1",
        "teams": "team-a,team-b",
    }


def test_ws_authorizer_context_teams_is_empty_when_the_token_has_none(monkeypatch):
    policy = _run_authorizer(monkeypatch, {"sub": "user-1", "custom:tenant_id": "tenant-1"})
    assert policy["context"]["teams"] == ""
