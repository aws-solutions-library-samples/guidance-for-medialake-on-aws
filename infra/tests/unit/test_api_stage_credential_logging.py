"""Request-body logging is off for the credential routes, and ONLY for them.

API Gateway data trace writes full request and response bodies to the execution
log group, which keeps them 90 days. ``POST /integrations`` and ``.../rotate`` carry an
API key in the request body, ``.../reveal`` returns one, and
``POST /me/account/change-password`` carries the user's passwords, so those routes must
not be traced. ``/downloads`` joined them (asset-downloads plan) because its responses
carry presigned S3 URLs, and ``/media`` plus ``GET``/``POST`` on ``/assets/{proxy+}``
joined them (TAMS playback speed-ups, R13) because their responses carry signed cookies,
presigned TAMS segment URLs and signed playback URLs. The decision (2026-09-24) was explicit that every other route
keeps its data trace, including ``/agents`` and ``/agents/{proxy+}`` (decided again
2026-11-12, when the explicit agents tree and its untraced pairs were removed), so this
pins both halves: the credential routes are off, and the stage
default is still on — a later edit cannot quietly widen or drop the exception.

"""

from __future__ import annotations

from aws_cdk import App, Stack, assertions

from constants import ApiGateway
from constructs.edge.rest_api import BaseApiGateway, BaseApiGatewayProps


def _stage_method_settings() -> list[dict]:
    app = App()
    stack = Stack(app, "TestStack")
    BaseApiGateway(
        stack,
        "Api",
        BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            enable_waf=False,
            deploy_api=True,
        ),
    )
    template = assertions.Template.from_stack(stack)
    stages = template.find_resources("AWS::ApiGateway::Stage")
    assert len(stages) == 1
    (stage,) = stages.values()
    return stage["Properties"]["MethodSettings"]


def _by_key(settings: list[dict]) -> dict[tuple[str, str], dict]:
    return {(s["ResourcePath"], s["HttpMethod"]): s for s in settings}


#: ``/downloads`` responses carry presigned S3 URLs (asset-downloads plan): logged, any
#: reader of the execution log could replay one until it expires.
_CREDENTIAL_PATHS = (
    "/~1integrations",
    "/~1integrations~1{proxy+}",
    "/~1me",
    "/~1me~1{proxy+}",
    "/~1downloads",
    "/~1downloads~1{proxy+}",
    "/~1media",
    "/~1media~1{proxy+}",
)
_METHODS = ("DELETE", "GET", "PATCH", "POST", "PUT")


def test_the_stage_default_still_traces_every_other_route():
    default = _by_key(_stage_method_settings())[("/*", "*")]
    assert default["DataTraceEnabled"] is True


def test_the_credential_routes_are_not_traced_for_any_method():
    by_key = _by_key(_stage_method_settings())
    for path in _CREDENTIAL_PATHS:
        for method in _METHODS:
            assert by_key[(path, method)]["DataTraceEnabled"] is False, (path, method)


def test_only_the_stage_wide_setting_uses_a_wildcard_method():
    # API Gateway rejects a `*` method on anything but `*/*` ("not a valid method
    # path") — CDK synthesises it happily, so only a deploy would find out.
    for setting in _stage_method_settings():
        if setting["HttpMethod"] == "*":
            assert setting["ResourcePath"] == "/*", setting["ResourcePath"]


def test_the_credential_routes_keep_everything_else_the_stage_has():
    # A method setting REPLACES the stage default for its method, so anything not
    # restated would silently change for these routes.
    by_key = _by_key(_stage_method_settings())
    default = by_key[("/*", "*")]
    for path in _CREDENTIAL_PATHS:
        for method in _METHODS:
            setting = by_key[(path, method)]
            for key in (
                "LoggingLevel",
                "MetricsEnabled",
                "ThrottlingRateLimit",
                "ThrottlingBurstLimit",
            ):
                assert setting[key] == default[key], (path, method, key)


def test_only_the_credential_download_identity_and_reset_routes_are_excepted():
    assert ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS == (
        "/integrations",
        "/integrations/{proxy+}",
        "/me",
        "/me/{proxy+}",
        "/downloads",
        "/downloads/{proxy+}",
        "/media",
        "/media/{proxy+}",
    )
    untraced = {
        (s["ResourcePath"], s["HttpMethod"])
        for s in _stage_method_settings()
        if not s["DataTraceEnabled"]
    }
    expected = (
        {(p, m) for p in _CREDENTIAL_PATHS for m in _METHODS}
        # Main's Me identity routes and public password reset (merge 6).
        | {(p, m) for p, methods in _ME_IDENTITY_ROUTES.items() for m in methods}
        | {(p, "POST") for p in _PASSWORD_RESET_PATHS}
        | {(_ASSETS_PROXY, m) for m in ("GET", "POST")}
        | {(_CONNECTORS_PROXY, "POST")}
    )
    assert untraced == expected


def test_the_agents_root_and_its_proxy_stay_traced():
    # Decided 2026-11-12: /agents and /agents/{proxy+} keep the stage default (data
    # trace on), as before the explicit agents tree; a method setting cannot target a
    # route below a proxy.
    by_key = _by_key(_stage_method_settings())
    for path in ("/~1agents", "/~1agents~1{proxy+}"):
        for method in _METHODS:
            assert (path, method) not in by_key, (path, method)
    assert not [key for key in by_key if key[0].startswith("/~1agents")]
    assert not hasattr(ApiGateway, "NO_DATA_TRACE_PATH_METHODS")


#: Explicit /me resources the Users Lambda serves; /me/{proxy+} does not cover them.
_ME_IDENTITY_ROUTES = {
    "/~1me~1account": ("GET",),
    "/~1me~1account~1change-password": ("POST",),
    "/~1me~1tenants": ("GET",),
    "/~1me~1active-tenant": ("GET", "PUT"),
    "/~1me~1assistant-context": ("GET",),
}


def test_the_me_identity_routes_are_untraced_including_change_password():
    by_key = _by_key(_stage_method_settings())
    default = by_key[("/*", "*")]
    for path, methods in _ME_IDENTITY_ROUTES.items():
        for method in methods:
            setting = by_key[(path, method)]
            assert setting["DataTraceEnabled"] is False, (path, method)
            assert setting["ThrottlingRateLimit"] == default["ThrottlingRateLimit"]


def test_the_identity_routes_match_what_the_users_stack_mounts():
    from constants import ApiGateway
    from stacks.users_service_stack import UsersServiceStack

    mounted = {
        "/me/" + path: methods
        for path, methods in UsersServiceStack.IDENTITY_ROUTES_ON_ME.items()
        if path
    }
    listed = {
        path: methods
        for path, methods in ApiGateway.NO_DATA_TRACE_ROUTE_METHODS.items()
        if path.startswith("/me/")
    }
    assert mounted == listed


_ASSETS_PROXY = "/~1assets~1{proxy+}"


def test_the_assets_proxy_is_untraced_only_for_the_methods_that_return_signed_urls():
    by_key = _by_key(_stage_method_settings())
    default = by_key[("/*", "*")]
    for method in ("GET", "POST"):
        setting = by_key[(_ASSETS_PROXY, method)]
        assert setting["DataTraceEnabled"] is False, method
        assert setting["ThrottlingRateLimit"] == default["ThrottlingRateLimit"]
    for method in ("DELETE", "PATCH", "PUT"):
        assert (_ASSETS_PROXY, method) not in by_key, method
    # The /assets root (list, create) returns no signed URL and keeps its trace.
    assert not [key for key in by_key if key[0] == "/~1assets"]


_CONNECTORS_PROXY = "/~1connectors~1{proxy+}"


def test_connectors_post_is_untraced_because_the_setup_key_is_in_its_response():
    # POST /connectors/{id}/setup/secret answers a new key once (design A.10). The
    # connectors API is mounted as /connectors/{proxy+} and no explicit resource below
    # it serves that route, so the proxy's POST is the setting that must be off.
    by_key = _by_key(_stage_method_settings())
    default = by_key[("/*", "*")]
    setting = by_key[(_CONNECTORS_PROXY, "POST")]
    assert setting["DataTraceEnabled"] is False
    for key in ("LoggingLevel", "MetricsEnabled", "ThrottlingRateLimit", "ThrottlingBurstLimit"):
        assert setting[key] == default[key], key
    assert default["DataTraceEnabled"] is True


def test_the_other_connectors_methods_and_the_root_keep_their_trace():
    # They return no key. Only POST below the proxy is excepted.
    by_key = _by_key(_stage_method_settings())
    for method in ("DELETE", "GET", "PATCH", "PUT"):
        assert (_CONNECTORS_PROXY, method) not in by_key, method
    assert not [key for key in by_key if key[0] == "/~1connectors"]


#: The public password-reset routes carry an email, a code and a new password.
_PASSWORD_RESET_PATHS = ("/~1password-reset~1request", "/~1password-reset~1confirm")


def test_password_reset_routes_are_untraced_and_throttled_on_their_own():
    by_key = _by_key(_stage_method_settings())
    default = by_key[("/*", "*")]
    expected = {
        "/~1password-reset~1request": (5, 10),
        "/~1password-reset~1confirm": (10, 20),
    }
    for path, (rate, burst) in expected.items():
        setting = by_key[(path, "POST")]
        assert setting["DataTraceEnabled"] is False
        assert (setting["ThrottlingRateLimit"], setting["ThrottlingBurstLimit"]) == (rate, burst)
        # Far below the stage default: an account-wide cap on reset email volume.
        assert rate < default["ThrottlingRateLimit"]
        assert setting["LoggingLevel"] == default["LoggingLevel"]
        assert setting["MetricsEnabled"] is True
