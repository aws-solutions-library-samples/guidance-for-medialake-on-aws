"""Route-level tests for the Integrations API.

These drive the real Powertools resolver (``app.resolve``) with API-Gateway-shaped
events, so they exercise the HANDLERS — not a reimplementation of their logic.

They exist because the domain previously had no route-level harness at all, which
let three behaviours ship with tests that could not detect their own removal:

* the server-side ``integrations:create`` gate (an authorization control) was
  "covered" by a test asserting ``RequestContext.has_permission``, a shared utility;
* the ``?status=`` list filter was "covered" by a test asserting a local copy of the
  filtering loop;
* the ``reveal`` handler — the only endpoint that returns plaintext — had no
  behavioural coverage at all, including the status gate that stops a *revoked*
  credential being exfiltrated.

Collaborators are patched at the route module, mirroring
``tests/dashboard/test_governance_routes.py``.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
_API_DIR = _INTEGRATIONS_SRC / "api"

TENANT_ID = "t-route-1"
USER_ID = "u-route-1"
TABLE = "test-integrations-table"


def _load_handler_module(monkeypatch):
    """Import the integrations API handler deterministically.

    Two path entries are needed. ``handler.py`` uses bare imports for both its own
    package (``from routes import ...``, ``from models import ...``) and for modules
    the Lambda layer supplies at runtime (``from domain.services import ...``,
    ``from infra.repositories import ...``) — the API bundle excludes ``domain/`` and
    ``infra/`` precisely because the layer provides them. So the api dir *and* the
    integrations root both go on ``sys.path``.

    Other domain suites register bare ``handler``/``routes``/``domain``/``infra``
    modules too, so any foreign ones are dropped first.
    """
    for mod_name in list(sys.modules):
        top = mod_name.split(".")[0]
        if top in ("handler", "models", "routes", "domain", "infra"):
            mod_file = getattr(sys.modules[mod_name], "__file__", "") or ""
            if not mod_file.startswith(str(_INTEGRATIONS_SRC)):
                del sys.modules[mod_name]

    for path in (str(_INTEGRATIONS_SRC), str(_API_DIR)):
        if path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)

    monkeypatch.setenv("INTEGRATIONS_TABLE_NAME", TABLE)
    monkeypatch.setenv("STACK_PREFIX", "ml2-test")

    import handler as handler_module  # noqa: PLC0415

    return handler_module


def _ctx(permissions: set[str], *, is_service: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        permissions=set(permissions),
        is_admin=False,
        is_service=is_service,
        is_api_key=False,
        principal_id="svc-1" if is_service else USER_ID,
        has_permission=lambda p: p in permissions,
    )


def _event(method: str, path: str, *, body=None, query=None, headers=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "requestId": "test-req",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }


_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="test-req",
    function_name="test",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
    get_remaining_time_in_millis=lambda: 30000,
)


def _resolve(app, event):
    resp = app.resolve(event, _LAMBDA_CTX)
    body = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], body


# ---------------------------------------------------------------------------
# The server-side create gate
# ---------------------------------------------------------------------------


class TestCreateRouteAuthorization:
    """``POST /integrations`` must refuse a caller without ``integrations:create``.

    Inline creation from the pipeline builder and provider onboarding goes through a
    UI gate; without this server check an unauthorized caller could POST directly.
    """

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from routes import create_integration as route  # noqa: PLC0415

        created: list = []
        monkeypatch.setattr(
            route.integration_service,
            "create_integration",
            lambda ctx, body: created.append(body) or SimpleNamespace(),
        )
        return SimpleNamespace(app=handler_module.app, route=route, created=created)

    def _body(self):
        return {
            "name": "route-test",
            "type": "pipeline_node",
            "authMethod": "api_key",
            "credentials": {"apiKey": "sk-test"},
        }

    def test_denies_caller_without_create_capability(self, api, monkeypatch):
        monkeypatch.setattr(api.route, "get_current_context", lambda: _ctx({"integrations:read"}))

        status, body = _resolve(api.app, _event("POST", "/integrations", body=self._body()))

        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        # The service must never be reached — the gate is the point.
        assert api.created == []

    def test_denies_caller_with_no_capabilities(self, api, monkeypatch):
        monkeypatch.setattr(api.route, "get_current_context", lambda: _ctx(set()))

        status, _ = _resolve(api.app, _event("POST", "/integrations", body=self._body()))

        assert status == 403
        assert api.created == []

    def test_error_does_not_leak_internal_detail(self, api, monkeypatch):
        monkeypatch.setattr(api.route, "get_current_context", lambda: _ctx(set()))

        _, body = _resolve(api.app, _event("POST", "/integrations", body=self._body()))

        message = body["error"]["message"]
        assert "integrations:create" in message  # names the capability needed
        assert "Traceback" not in message and TABLE not in message

    def test_allows_caller_holding_the_capability(self, api, monkeypatch):
        monkeypatch.setattr(api.route, "get_current_context", lambda: _ctx({"integrations:create"}))

        status, _ = _resolve(api.app, _event("POST", "/integrations", body=self._body()))

        # Reaches the service (the stub returns an empty object, so the response
        # shape is not asserted here — only that the gate let it through).
        assert status != 403
        assert len(api.created) == 1


# ---------------------------------------------------------------------------
# The ?status= list filter
# ---------------------------------------------------------------------------


class TestListRouteStatusFilter:
    """``GET /integrations?status=`` must actually filter.

    The parameter used to be accepted and ignored, so the console showed an
    unfiltered list while claiming to be filtered.
    """

    PAGE = [
        {"integration_id": "a", "name": "a", "status": "active"},
        {"integration_id": "b", "name": "b", "status": "expired"},
        {"integration_id": "c", "name": "c", "status": "revoked"},
        {"integration_id": "d", "name": "d", "status": "deleted"},
        {"integration_id": "e", "name": "e", "status": "active"},
    ]

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from routes import list_integrations as route  # noqa: PLC0415

        calls: list = []

        def _list_by_tenant(**kwargs):
            calls.append(kwargs)
            return list(self.PAGE), None

        monkeypatch.setattr(route.integration_service.repository, "list_by_tenant", _list_by_tenant)
        monkeypatch.setattr(route, "get_current_context", lambda: _ctx({"integrations:list"}))
        return SimpleNamespace(app=handler_module.app, calls=calls)

    def _ids(self, body):
        return [item["integrationId"] for item in body["data"]["items"]]

    def test_no_filter_returns_all_but_deleted(self, api):
        status, body = _resolve(api.app, _event("GET", "/integrations"))
        assert status == 200
        assert self._ids(body) == ["a", "b", "c", "e"]

    @pytest.mark.parametrize(
        "requested,expected",
        [("active", ["a", "e"]), ("expired", ["b"]), ("revoked", ["c"])],
    )
    def test_filters_to_requested_status(self, api, requested, expected):
        _, body = _resolve(api.app, _event("GET", "/integrations", query={"status": requested}))
        assert self._ids(body) == expected

    def test_deleted_can_never_be_selected(self, api):
        _, body = _resolve(api.app, _event("GET", "/integrations", query={"status": "deleted"}))
        assert self._ids(body) == []

    def test_unknown_status_returns_empty_not_everything(self, api):
        _, body = _resolve(api.app, _event("GET", "/integrations", query={"status": "nope"}))
        assert self._ids(body) == []

    def test_type_filter_still_reaches_the_query(self, api):
        _resolve(api.app, _event("GET", "/integrations", query={"type": "pipeline_node"}))
        assert api.calls[-1]["type_filter"] == "pipeline_node"


# ---------------------------------------------------------------------------
# Capability-gated service credential resolution
# ---------------------------------------------------------------------------


class TestServiceResolveRoute:
    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from routes import resolve_credential as route  # noqa: PLC0415

        service_ctx = _ctx({"integrations.credentials:resolve"}, is_service=True)
        service_ctx.tenant_id = ""
        service_ctx.principal_id = "connector-worker"
        monkeypatch.setattr(route, "get_current_context", lambda: service_ctx)

        calls: list[dict] = []

        def _get_credentials(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                model_dump=lambda **_: {
                    "integrationId": kwargs["integration_id"],
                    "secretArn": "arn:aws:secretsmanager:::secret:tams",
                    "authMethod": "oauth2_client_credentials",
                    "status": "active",
                    "versionStage": "AWSCURRENT",
                    "provider": "tams",
                }
            )

        monkeypatch.setattr(route.integration_service, "get_credentials", _get_credentials)
        return SimpleNamespace(app=handler_module.app, route=route, calls=calls, ctx=service_ctx)

    def test_uses_service_identity_and_the_tenant_the_authorizer_admitted(self, api):
        # The authorizer resolves a service call's tenant against the verified role
        # (its own tag, or the signed X-Tenant-ID a platform service names) and puts
        # it in the context; the route reads it there.
        api.ctx.tenant_id = TENANT_ID
        status, body = _resolve(
            api.app,
            _event(
                "POST",
                "/integrations/int-1/resolve",
                headers={
                    "X-Source-Service": "connector-worker",
                    "X-Tenant-ID": TENANT_ID,
                },
            ),
        )

        assert status == 200
        assert body["data"]["provider"] == "tams"
        assert api.calls == [
            {
                "tenant_id": TENANT_ID,
                "integration_id": "int-1",
                "consumer": "service:connector-worker",
            }
        ]

    def test_a_raw_tenant_header_is_never_trusted(self, api):
        """No admitted tenant in the context: a header naming one changes nothing."""
        status, body = _resolve(
            api.app,
            _event(
                "POST",
                "/integrations/int-1/resolve",
                headers={"X-Source-Service": "connector-worker", "X-Tenant-ID": TENANT_ID},
            ),
        )
        assert status == 400
        assert api.calls == []

    def test_requires_an_admitted_tenant(self, api):
        status, body = _resolve(
            api.app,
            _event(
                "POST",
                "/integrations/int-1/resolve",
                headers={"X-Source-Service": "connector-worker"},
            ),
        )

        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert api.calls == []

    def test_public_route_does_not_trust_a_tenant_header_from_a_user(self, api, monkeypatch):
        user_ctx = _ctx(set())
        user_ctx.tenant_id = ""
        monkeypatch.setattr(api.route, "get_current_context", lambda: user_ctx)

        status, body = _resolve(
            api.app,
            _event(
                "POST",
                "/integrations/int-1/resolve",
                headers={"X-Tenant-ID": TENANT_ID},
            ),
        )

        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert api.calls == []


# ---------------------------------------------------------------------------
# The reveal handler
# ---------------------------------------------------------------------------


class TestRevealRoute:
    """``POST /integrations/{id}/reveal`` — the only route returning plaintext."""

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from routes import reveal_credential as route  # noqa: PLC0415

        records: dict = {}
        audits: list = []
        secret = {"value": {"apiKey": "sk-live-value"}}

        monkeypatch.setattr(
            route.integration_service.repository,
            "get_by_id",
            lambda tenant_id, integration_id: records.get(integration_id),
        )
        monkeypatch.setattr(
            route.integration_service.repository,
            "create_audit_record",
            lambda audit: audits.append(audit),
        )
        monkeypatch.setattr(
            route.integration_service.secrets_gateway,
            "get_secret_value",
            lambda secret_arn: secret["value"],
        )
        monkeypatch.setattr(
            route,
            "get_current_context",
            lambda: _ctx({"integrations.credentials:reveal"}),
        )
        return SimpleNamespace(
            app=handler_module.app, records=records, audits=audits, secret=secret, route=route
        )

    @staticmethod
    def _record(status: str = "active"):
        return {
            "integration_id": "int-1",
            "status": status,
            "secret_arn": "arn:aws:secretsmanager:::secret:x",
            "auth_method": "api_key",
            "provider": "fireworks",
        }

    def test_returns_the_value_for_an_active_integration(self, api):
        api.records["int-1"] = self._record()

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 200
        assert body["data"]["value"] == {"apiKey": "sk-live-value"}
        assert body["data"]["integrationId"] == "int-1"

    def test_success_is_audited(self, api):
        api.records["int-1"] = self._record()

        _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert len(api.audits) == 1
        audit = api.audits[0]
        assert audit.result == "success"
        assert audit.performed_by == USER_ID
        # The audit row is what makes a cleartext handout traceable.
        assert audit.metadata["cleartext"] is True

    @pytest.mark.parametrize("status_value", ["revoked", "expired", "inactive", "failed"])
    def test_refuses_a_non_active_integration(self, api, status_value):
        """The plaintext path must not be more permissive than ``resolve``.

        ``revoked`` is an explicit security decision; returning that secret in
        cleartext would defeat it.
        """
        api.records["int-1"] = self._record(status_value)

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 400
        assert body["error"]["code"] == "INTEGRATION_NOT_ACTIVE"
        assert "sk-live-value" not in json.dumps(body)

    def test_refused_attempt_is_audited_as_a_failure(self, api):
        """Probing a revoked credential is exactly what an operator needs to see."""
        api.records["int-1"] = self._record("revoked")

        _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert [a.result for a in api.audits] == ["failure"]

    @pytest.mark.parametrize(
        "grants",
        [
            {"*:*"},  # tenant super-admin wildcard
            {"*:reveal"},  # global action wildcard
            {"integrations:read"},  # masked-record read
            {"integrations.credentials:resolve"},  # ARN-only resolve
            set(),  # nothing
        ],
    )
    def test_denies_callers_without_an_explicit_reveal_grant(self, api, monkeypatch, grants):
        """Wildcards must not reach the plaintext route while the gateway logs response bodies.

        The edge authorizer's matcher is wildcard-aware, so ``*:*`` satisfies the
        capability — which would defeat the control that keeps reveal latent. The
        route therefore demands the exact string.
        """
        monkeypatch.setattr(api.route, "get_current_context", lambda: _ctx(grants))
        api.records["int-1"] = self._record()

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert "sk-live-value" not in json.dumps(body)
        # Denied attempts are audited — an unauthorized principal probing the
        # plaintext route is what an operator needs to see.
        assert [a.result for a in api.audits] == ["failure"]

    def test_missing_integration_is_404_and_audited(self, api):
        status, body = _resolve(api.app, _event("POST", "/integrations/ghost/reveal"))

        assert status == 404
        assert body["error"]["code"] == "INTEGRATION_NOT_FOUND"
        assert [a.result for a in api.audits] == ["failure"]

    def test_soft_deleted_is_404_not_400(self, api):
        """A deleted record must look absent, not merely inactive."""
        api.records["int-1"] = self._record("deleted")

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 404
        assert body["error"]["code"] == "INTEGRATION_NOT_FOUND"

    def test_secrets_manager_failure_is_502_and_audited(self, api, monkeypatch):
        from routes import reveal_credential as route  # noqa: PLC0415

        api.records["int-1"] = self._record()

        def _boom(secret_arn):
            raise RuntimeError("kms denied")

        monkeypatch.setattr(route.integration_service.secrets_gateway, "get_secret_value", _boom)

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 502
        assert body["error"]["code"] == "CREDENTIAL_UNAVAILABLE"
        # A failed reveal is still an access ATTEMPT on plaintext.
        assert [a.result for a in api.audits] == ["failure"]
        # The underlying error must not be echoed to the caller.
        assert "kms denied" not in json.dumps(body)

    def test_service_caller_must_supply_a_tenant_header(self, api, monkeypatch):
        from routes import reveal_credential as route  # noqa: PLC0415

        service_ctx = _ctx({"integrations.credentials:reveal"}, is_service=True)
        service_ctx.tenant_id = ""  # services carry no tenant claim
        monkeypatch.setattr(route, "get_current_context", lambda: service_ctx)

        status, body = _resolve(api.app, _event("POST", "/integrations/int-1/reveal"))

        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"

    def test_a_service_caller_uses_the_tenant_the_authorizer_admitted(self, api, monkeypatch):
        """A service's tenant is resolved by the authorizer against its verified role."""
        from routes import reveal_credential as route  # noqa: PLC0415

        service_ctx = _ctx({"integrations.credentials:reveal"}, is_service=True)
        service_ctx.tenant_id = TENANT_ID
        monkeypatch.setattr(route, "get_current_context", lambda: service_ctx)
        api.records["int-1"] = self._record()

        status, body = _resolve(
            api.app,
            _event("POST", "/integrations/int-1/reveal", headers={"X-Tenant-ID": TENANT_ID}),
        )

        assert status == 200
        assert body["data"]["value"] == {"apiKey": "sk-live-value"}
        # The caller is recorded as a service principal, not a user.
        assert api.audits[0].performed_by == "service:svc-1"

    def test_a_raw_tenant_header_is_never_trusted(self, api, monkeypatch):
        """A header the authorizer did not admit cannot choose the tenant."""
        from routes import reveal_credential as route  # noqa: PLC0415

        service_ctx = _ctx({"integrations.credentials:reveal"}, is_service=True)
        service_ctx.tenant_id = ""
        monkeypatch.setattr(route, "get_current_context", lambda: service_ctx)
        api.records["int-1"] = self._record()

        status, _ = _resolve(
            api.app,
            _event("POST", "/integrations/int-1/reveal", headers={"x-tenant-id": TENANT_ID}),
        )

        assert status == 400


# ---------------------------------------------------------------------------
# Page-size validation on the list route
# ---------------------------------------------------------------------------


class TestListPageSizeValidation:
    """``GET /integrations?limit=…`` must reject 0 / negative / junk with a 400
    before the value reaches the repository, where a negative DynamoDB ``Limit``
    surfaced as an SDK parameter failure (500) instead of a client error."""

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from routes import list_integrations as route  # noqa: PLC0415

        calls: list[dict] = []

        def _list_by_tenant(**kwargs):
            calls.append(kwargs)
            return [], None

        monkeypatch.setattr(route.integration_service.repository, "list_by_tenant", _list_by_tenant)
        monkeypatch.setattr(route, "get_current_context", lambda: _ctx({"integrations:read"}))
        return SimpleNamespace(app=handler_module.app, calls=calls)

    @pytest.mark.parametrize("raw", ["0", "-5", "abc", "1.5"])
    def test_invalid_limit_is_400_and_never_queries(self, api, raw):
        status, body = _resolve(api.app, _event("GET", "/integrations", query={"limit": raw}))

        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert api.calls == []

    def test_oversized_limit_is_clamped(self, api):
        status, _ = _resolve(api.app, _event("GET", "/integrations", query={"limit": "999"}))

        assert status == 200
        assert api.calls[0]["limit"] == 100

    def test_default_when_absent(self, api):
        status, _ = _resolve(api.app, _event("GET", "/integrations"))

        assert status == 200
        assert api.calls[0]["limit"] == 20


# ---------------------------------------------------------------------------
# DELETE's in-use check — a signed call as integrations-service
# ---------------------------------------------------------------------------


class TestDeleteReferenceCheckIsASignedServiceCall:
    """``DELETE /integrations/{id}`` refuses to delete an integration a model provider
    still names. The check is a ``GET /models/providers`` the service makes AS ITSELF:
    it must carry the signed identity proof and name ``integrations-service`` (the id
    IntegrationServiceStack's roles are bound to, seeded with ``models:read``) —
    otherwise the authorizer refuses it and the check degrades to "no references"."""

    def test_the_lookup_is_signed_as_integrations_service(self, monkeypatch):
        _load_handler_module(monkeypatch)
        from routes import delete_integration as route  # noqa: PLC0415

        from shared_utilities import service_urls  # noqa: PLC0415

        monkeypatch.setenv(
            "PLATFORM_API_BASE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
        )
        service_urls.reset_cache()

        class _Creds:
            access_key = "AKIAIOSFODNN7EXAMPLE"
            secret_key = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
            token = "SESSION"

            def get_frozen_credentials(self):
                return self

        class _Session:
            def get_credentials(self):
                return _Creds()

        sent: dict = {}

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(
                    {"data": {"items": [{"providerId": "p-1", "credentialRef": "int-1"}]}}
                ).encode()

        def _urlopen(request, timeout=None):
            sent["url"] = request.full_url
            sent["headers"] = {k.lower(): v for k, v in request.header_items()}
            return _Response()

        monkeypatch.setattr(route, "BotocoreSession", _Session)
        monkeypatch.setattr(route.urllib.request, "urlopen", _urlopen)
        try:
            providers = route._get_providers_using_integration(TENANT_ID, "int-1")
        finally:
            service_urls.reset_cache()

        assert providers == [{"providerId": "p-1", "credentialRef": "int-1"}]
        assert sent["url"].endswith("/v1/models/providers")
        headers = sent["headers"]
        assert headers["x-source-service"] == "integrations-service"
        assert headers["x-tenant-id"] == TENANT_ID
        assert "Action=GetCallerIdentity" in headers["x-ml-identity-proof"]
        assert "x-ml-identity-proof" in headers["authorization"]


# ---------------------------------------------------------------------------
# The connection test route and its optional expectations body
# ---------------------------------------------------------------------------


class TestTestConnectionRoute:
    """``POST /integrations/{id}/test``: optional body, closed validation, 404."""

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from domain.probes import ProbeExpectations  # noqa: PLC0415
        from domain.services import IntegrationNotFoundError  # noqa: PLC0415
        from routes import test_connection as route  # noqa: PLC0415

        ctx = _ctx({"integrations:test"})
        monkeypatch.setattr(route, "get_current_context", lambda: ctx)
        calls: list = []

        def _test(ctx_, integration_id, expect):
            calls.append((integration_id, expect))
            if integration_id == "missing":
                raise IntegrationNotFoundError(integration_id)
            return SimpleNamespace(
                model_dump=lambda **_: {
                    "status": "success",
                    "latency_ms": 1.0,
                    "message": "ok",
                    "tested_at": "2026-11-08T00:00:00Z",
                    "probe": "tams",
                    "reason": "OK",
                    "checks": [{"name": "token_granted", "status": "passed"}],
                    "facts": {"granted_scopes": ["tams-api/read"]},
                }
            )

        monkeypatch.setattr(route.integration_service, "test_connection", _test)
        return SimpleNamespace(
            app=handler_module.app, calls=calls, ctx=ctx, none=ProbeExpectations.NONE
        )

    def _post(self, api, body=None, integration_id="int-1"):
        return _resolve(api.app, _event("POST", f"/integrations/{integration_id}/test", body=body))

    def test_no_body_means_no_expectations(self, api):
        status, body = self._post(api)

        assert status == 200
        assert api.calls == [("int-1", api.none)]
        assert body["data"]["probe"] == "tams"
        assert body["data"]["facts"] == {"grantedScopes": ["tams-api/read"]}

    def test_empty_body_means_no_expectations(self, api):
        status, _ = self._post(api, {})
        assert status == 200
        assert api.calls[0][1] == api.none

    def test_expectations_reach_the_service(self, api):
        status, _ = self._post(
            api,
            {
                "expect": {
                    "purpose": "write",
                    "requiredScopes": ["tams-api/extra"],
                    "sameEndpointAs": "int-2",
                }
            },
        )

        assert status == 200
        expect = api.calls[0][1]
        assert expect.purpose == "write"
        assert expect.required_scopes == {"tams-api/extra"}
        assert expect.same_endpoint_as == "int-2"

    @pytest.mark.parametrize("purpose", ("read", "write", "webhook"))
    def test_every_purpose_reaches_the_service(self, api, purpose):
        status, _ = self._post(api, {"expect": {"purpose": purpose}})

        assert status == 200
        assert api.calls[0][1].purpose == purpose

    @pytest.mark.parametrize(
        ("body", "field"),
        (
            ({"expect": {"purpose": "write", "extra": 1}}, "expect.extra"),
            ({"expect": {"purpose": "admin"}}, "expect.purpose"),
            ({"expect": {"requiredScopes": ["s"] * 21}}, "expect.requiredScopes"),
            ({"expect": {"requiredScopes": ["bad scope"]}}, "expect.requiredScopes"),
            ({"expect": {"sameEndpointAs": "../x"}}, "expect.sameEndpointAs"),
            ({"unknown": True}, "unknown"),
        ),
    )
    def test_invalid_body_is_a_400_naming_the_field(self, api, body, field):
        status, response = self._post(api, body)

        assert status == 400
        assert field.split(".")[-1] in json.dumps(response)
        assert api.calls == []

    def test_an_empty_tenant_context_is_refused(self, api):
        api.ctx.tenant_id = ""
        status, body = self._post(api)

        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert api.calls == []

    def test_missing_integration_is_404(self, api):
        status, body = self._post(api, integration_id="missing")

        assert status == 404
        assert body["error"]["code"] == "INTEGRATION_NOT_FOUND"


# ---------------------------------------------------------------------------
# OAuth sign-in routes
# ---------------------------------------------------------------------------


class TestOAuthSignInRoutes:
    """Both steps need a signed-in user holding ``integrations:update``."""

    CALLBACK = "https://app.example.com/integrations/oauth/callback"

    @pytest.fixture
    def api(self, monkeypatch):
        handler_module = _load_handler_module(monkeypatch)
        from domain.oauth_signin import OAuthStateInvalidError, SignInStarted  # noqa: PLC0415
        from routes import oauth_sign_in as route  # noqa: PLC0415

        calls: list = []

        def start(ctx, integration_id, redirect_uri):
            calls.append(("start", integration_id, redirect_uri))
            return SignInStarted(
                authorize_url="https://account.example.com/authorize?state=abc",
                expires_at=datetime(2026, 12, 9, 12, 10, tzinfo=UTC),
            )

        def complete(ctx, code, state):
            calls.append(("complete", code, state))
            raise OAuthStateInvalidError("The sign-in is unknown, expired or already used")

        monkeypatch.setattr(route.oauth_sign_in_service, "start", start)
        monkeypatch.setattr(route.oauth_sign_in_service, "complete", complete)
        return SimpleNamespace(app=handler_module.app, route=route, calls=calls)

    def _as(self, api, monkeypatch, ctx):
        monkeypatch.setattr(api.route, "get_current_context", lambda: ctx)

    def test_start_returns_the_authorize_url(self, api, monkeypatch):
        self._as(api, monkeypatch, _ctx({"integrations:update"}))
        status, body = _resolve(
            api.app,
            _event(
                "POST",
                "/integrations/int-1/oauth/authorize",
                body={"redirectUri": self.CALLBACK},
            ),
        )
        assert status == 200
        assert body["data"]["authorizeUrl"].startswith("https://account.example.com/")
        assert body["data"]["expiresAt"] == "2026-12-09T12:10:00+00:00"
        assert api.calls == [("start", "int-1", self.CALLBACK)]

    def test_complete_answers_one_error_for_a_bad_state(self, api, monkeypatch):
        self._as(api, monkeypatch, _ctx({"integrations:update"}))
        status, body = _resolve(
            api.app,
            _event("POST", "/integrations/oauth/complete", body={"code": "c", "state": "s"}),
        )
        assert status == 400
        assert body["error"]["code"] == "OAUTH_STATE_INVALID"

    @pytest.mark.parametrize(
        ("method", "path", "payload"),
        [
            ("POST", "/integrations/int-1/oauth/authorize", {"redirectUri": CALLBACK}),
            ("POST", "/integrations/oauth/complete", {"code": "c", "state": "s"}),
        ],
    )
    def test_both_need_the_update_right(self, api, monkeypatch, method, path, payload):
        self._as(api, monkeypatch, _ctx({"integrations:read"}))
        status, _ = _resolve(api.app, _event(method, path, body=payload))
        assert status == 403
        assert api.calls == []

    def test_a_service_caller_has_no_user_to_bind_the_sign_in_to(self, api, monkeypatch):
        self._as(api, monkeypatch, _ctx({"integrations:update"}, is_service=True))
        status, _ = _resolve(
            api.app,
            _event("POST", "/integrations/oauth/complete", body={"code": "c", "state": "s"}),
        )
        assert status == 403
        assert api.calls == []

    def test_an_unexpected_field_or_missing_state_is_refused(self, api, monkeypatch):
        self._as(api, monkeypatch, _ctx({"integrations:update"}))
        status, _ = _resolve(
            api.app, _event("POST", "/integrations/oauth/complete", body={"code": "c"})
        )
        assert status in (400, 422)
        assert api.calls == []
