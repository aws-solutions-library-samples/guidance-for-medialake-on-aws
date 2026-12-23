"""Tests for shared_utilities.middleware tenant validation."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.middleware import (
    _build_request_context,
    api_middleware,
    background_middleware,
)
from shared_utilities.request_context import clear_request_context

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(
    *,
    tenant_id: str | None = "t-valid",
    user_id: str = "u-123",
    path: str = "/assets",
) -> dict:
    """Build a minimal API Gateway v1 event with authorizer claims."""
    claims: dict = {
        "sub": user_id,
        "email": "user@example.com",
    }
    if tenant_id is not None:
        claims["custom:tenant_id"] = tenant_id

    return {
        "path": path,
        "httpMethod": "GET",
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "req-1",
        },
    }


def _make_lambda_context() -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "test-fn"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    return ctx


def _create_middleware_handler(inner_fn=None):
    """Wrap a simple inner function with api_middleware and return the handler."""
    logger = MagicMock()
    tracer = MagicMock()
    metrics = MagicMock()

    # Powertools decorators are stacked; mock them to be passthrough
    metrics.log_metrics.return_value = lambda fn: fn
    tracer.capture_lambda_handler = lambda fn, **_kwargs: fn
    logger.inject_lambda_context.return_value = lambda fn: fn
    logger.append_keys = MagicMock()
    logger.warning = MagicMock()

    if inner_fn is None:

        def inner_fn(event, context):
            return {"statusCode": 200, "headers": {}, "body": "ok"}

    decorated = api_middleware(logger, tracer, metrics, log_event=False)(inner_fn)
    return decorated, logger


# ---------------------------------------------------------------------------
# Tenant validation in api_middleware — no paths are exempt
# ---------------------------------------------------------------------------


class TestMiddlewareTenantValidation:
    """Tests for tenant_id validation inside api_middleware."""

    def setup_method(self):
        clear_request_context()

    def teardown_method(self):
        clear_request_context()

    def test_rejects_empty_tenant_id(self):
        """Requests with empty-string tenant_id must be rejected."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="")
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_rejects_null_tenant_id(self):
        """Requests with None/missing tenant_id must be rejected."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id=None)
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_rejects_whitespace_only_tenant_id(self):
        """Requests with whitespace-only tenant_id must be rejected."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="   ")
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_allows_default_tenant(self):
        """'default' is a legitimate tenant and must pass validation."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="default")
        response = handler(event, _make_lambda_context())
        assert response["statusCode"] == 200

    def test_allows_real_tenant(self):
        """A normal non-empty tenant_id must pass validation."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="t-abc-123")
        response = handler(event, _make_lambda_context())
        assert response["statusCode"] == 200

    def test_rejects_me_tenants_without_tenant_id(self):
        """/me/tenants is NOT exempt — must have tenant_id like all other paths."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="", path="/me/tenants")
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_rejects_me_active_tenant_without_tenant_id(self):
        """/me/active-tenant is NOT exempt — must have tenant_id like all other paths."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="", path="/me/active-tenant")
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_logs_warning_on_rejection(self):
        """A warning should be logged when a request is rejected."""
        handler, mock_logger = _create_middleware_handler()
        event = _make_event(tenant_id="", path="/assets")
        with pytest.raises(ForbiddenError):
            handler(event, _make_lambda_context())
        mock_logger.warning.assert_called_once()

    def test_context_cleared_after_rejection(self):
        """Request context must be cleaned up even after ForbiddenError."""
        handler, _logger = _create_middleware_handler()
        event = _make_event(tenant_id="")
        with pytest.raises(ForbiddenError):
            handler(event, _make_lambda_context())
        from shared_utilities.request_context import get_request_context

        ctx = get_request_context()
        assert ctx.tenant_id == ""  # default empty context
        assert ctx.user_id == ""


# ---------------------------------------------------------------------------
# metadata_grants extraction (Schema Service)
# ---------------------------------------------------------------------------


class TestMetadataGrantsExtraction:
    """The custom Lambda authorizer's ``metadataGrants`` context field is
    surfaced onto RequestContext.metadata_grants_json (verbatim)."""

    def _flat_authorizer_event(self, *, metadata_grants=None):
        # The custom Lambda authorizer emits a FLAT context dict under
        # ``authorizer`` (camelCase keys), not nested under ``claims``.
        authorizer = {
            "userId": "u-1",
            "principalId": "u-1",
            "tenantId": "t-1",
            "principalType": "user",
            "permissions": "assets:read",
        }
        if metadata_grants is not None:
            authorizer["metadataGrants"] = metadata_grants
        return {
            "path": "/schemas/capabilities",
            "httpMethod": "GET",
            "headers": {"Content-Type": "application/json"},
            "requestContext": {"authorizer": authorizer, "requestId": "req-1"},
        }

    def test_metadata_grants_field_surfaced_verbatim(self):
        from shared_utilities.middleware import _build_request_context

        grants_json = '[{"actions":["write"],"namespaces":["*"]}]'
        ctx = _build_request_context(self._flat_authorizer_event(metadata_grants=grants_json))
        # Verbatim — byte-exact so the effective-capabilities ETag can hash it.
        assert ctx.metadata_grants_json == grants_json
        assert len(ctx.metadata_grants) == 1
        assert ctx.metadata_grants[0].actions == ["write"]

    def test_absent_field_defaults_empty(self):
        from shared_utilities.middleware import _build_request_context

        ctx = _build_request_context(self._flat_authorizer_event())
        assert ctx.metadata_grants_json == ""
        assert ctx.metadata_grants == []

    def test_malformed_field_surfaced_but_parses_empty(self):
        from shared_utilities.middleware import _build_request_context

        # A non-JSON / malformed context string is surfaced verbatim (the
        # middleware never re-serializes or validates it — that is the ETag
        # input), but the RequestContext.metadata_grants property fails closed
        # to [] so a broken field confers no authority (deny-by-default).
        malformed = "not-json{["
        ctx = _build_request_context(self._flat_authorizer_event(metadata_grants=malformed))
        assert ctx.metadata_grants_json == malformed
        assert ctx.metadata_grants == []

    def test_cognito_authorizer_has_no_grants_field(self):
        from shared_utilities.middleware import _build_request_context

        # Cognito authorizer nests claims and emits no metadataGrants.
        event = {
            "path": "/schemas/capabilities",
            "httpMethod": "GET",
            "headers": {},
            "requestContext": {
                "authorizer": {"claims": {"sub": "u-1", "custom:tenant_id": "t-1"}},
            },
        }
        ctx = _build_request_context(event)
        assert ctx.metadata_grants_json == ""
        assert ctx.metadata_grants == []


class TestMiddlewareAwsIamBoundary:
    """An AWS_IAM method is an IAM boundary: API Gateway verified the SigV4
    signature and no authorizer ran, so there is no tenant claim. The handler
    binds the caller from ``requestContext.identity`` itself (the agents
    routes, the teams agents reads). A request an authorizer ran for is never
    treated as one, whatever its identity block says."""

    def setup_method(self):
        clear_request_context()

    def teardown_method(self):
        clear_request_context()

    @staticmethod
    def _iam_event(path: str = "/agents/runs/run_1/context") -> dict:
        return {
            "path": path,
            "httpMethod": "POST",
            "headers": {"Content-Type": "application/json"},
            "requestContext": {
                "requestId": "req-1",
                "identity": {
                    "userArn": "arn:aws:sts::123456789012:assumed-role/runtime-role/session",
                    "caller": "AROAEXAMPLE:session",
                    "accountId": "123456789012",
                },
            },
        }

    def test_an_aws_iam_request_reaches_the_handler(self):
        handler, _logger = _create_middleware_handler()
        response = handler(self._iam_event(), _make_lambda_context())
        assert response["statusCode"] == 200

    def test_an_authorized_request_with_no_tenant_is_still_refused(self):
        handler, _logger = _create_middleware_handler()
        event = self._iam_event()
        event["requestContext"]["authorizer"] = {"claims": {"sub": "u-1"}}
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())

    def test_a_request_with_neither_authorizer_nor_signature_is_refused(self):
        handler, _logger = _create_middleware_handler()
        event = self._iam_event()
        event["requestContext"]["identity"] = {"sourceIp": "203.0.113.1"}
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())


# ---------------------------------------------------------------------------
# Tenantless bootstrap — decided by the custom authorizer, not by the handler
# ---------------------------------------------------------------------------


class TestMiddlewareTenantlessFlag:
    """An empty tenant passes only when the custom authorizer stamped tenantlessRoute."""

    def setup_method(self):
        clear_request_context()

    def teardown_method(self):
        clear_request_context()

    @staticmethod
    def _custom_authorizer_event(**context) -> dict:
        return {
            "path": "/invitations/accept",
            "httpMethod": "POST",
            "headers": {},
            "requestContext": {
                "authorizer": {"userId": "u-1", "tenantId": "", "principalType": "user", **context},
                "requestId": "req-1",
            },
        }

    def test_flagged_request_passes_without_tenant(self):
        handler, _ = _create_middleware_handler()
        event = self._custom_authorizer_event(tenantlessRoute="true")
        assert handler(event, _make_lambda_context())["statusCode"] == 200

    @pytest.mark.parametrize("flag", [None, "", "false", "True", "1"])
    def test_anything_but_exact_true_is_rejected(self, flag):
        handler, _ = _create_middleware_handler()
        ctx = {} if flag is None else {"tenantlessRoute": flag}
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(self._custom_authorizer_event(**ctx), _make_lambda_context())

    def test_flag_in_jwt_claims_is_ignored(self):
        """Claims are token content; only the authorizer's own context counts."""
        handler, _ = _create_middleware_handler()
        event = _make_event(tenant_id=None, path="/invitations/accept")
        event["requestContext"]["authorizer"]["claims"]["tenantlessRoute"] = "true"
        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            handler(event, _make_lambda_context())


# ---------------------------------------------------------------------------
# Member role — the custom authorizer's memberRole, never a token claim
# ---------------------------------------------------------------------------


class TestMiddlewareMemberRole:
    @staticmethod
    def _custom_authorizer_event(**context) -> dict:
        return {
            "path": "/pipelines",
            "httpMethod": "GET",
            "headers": {},
            "requestContext": {
                "authorizer": {"userId": "u-1", "tenantId": "t-1", **context},
                "requestId": "req-1",
            },
        }

    def test_authorizer_role_reaches_context(self):
        ctx = _build_request_context(self._custom_authorizer_event(memberRole="admin"))
        assert ctx.member_role == "admin"

    def test_absent_role_is_empty(self):
        assert _build_request_context(self._custom_authorizer_event()).member_role == ""

    def test_role_in_jwt_claims_is_ignored(self):
        event = _make_event(tenant_id="t-1")
        event["requestContext"]["authorizer"]["claims"]["memberRole"] = "admin"
        assert _build_request_context(event).member_role == ""


class TestMiddlewareActorKind:
    """``actorKind``: who a pipeline node's collections call acts as. Authorizer context only."""

    _event = staticmethod(TestMiddlewareMemberRole._custom_authorizer_event)

    @pytest.mark.parametrize("kind", ["user", "team", "service"])
    def test_the_authorizers_value_reaches_context(self, kind):
        assert _build_request_context(self._event(actorKind=kind)).actor_kind == kind

    def test_absent_or_unknown_is_empty(self):
        assert _build_request_context(self._event()).actor_kind == ""
        assert _build_request_context(self._event(actorKind="admin")).actor_kind == ""

    def test_a_value_in_jwt_claims_is_ignored(self):
        event = _make_event(tenant_id="t-1")
        event["requestContext"]["authorizer"]["claims"]["actorKind"] = "service"
        assert _build_request_context(event).actor_kind == ""


# ---------------------------------------------------------------------------
# X-Ray: redacted summaries instead of Powertools' raw response capture
# ---------------------------------------------------------------------------


class _RecordingTracer:
    """A tracer double that records the capture options and the metadata put."""

    disabled = False

    def __init__(self):
        self.capture_kwargs: list[dict] = []
        self.metadata: dict = {}

    def capture_lambda_handler(self, fn, **kwargs):
        self.capture_kwargs.append(kwargs)
        return fn

    def put_metadata(self, key, value, namespace=None):
        self.metadata[key] = value

    def put_annotation(self, key, value):
        pass


_PRESIGNED = (
    "https://bucket.s3.amazonaws.com/k/seg.ts?AWSAccessKeyId=AKIDEXAMPLE"
    "&Signature=sigSENTINEL&x-amz-security-token=tokSENTINEL&Expires=1767225600"
)


def _segments_handler(event, context):
    body = [
        {"object_id": "o-1", "timerange": "[0:0_6:0)", "get_urls": [{"url": _PRESIGNED}]},
    ]
    return {"statusCode": 200, "headers": {}, "body": json.dumps(body)}


def _traced_handler(middleware, inner_fn=_segments_handler):
    logger = MagicMock()
    tracer = _RecordingTracer()
    metrics = MagicMock()
    metrics.log_metrics.return_value = lambda fn: fn
    logger.inject_lambda_context.return_value = lambda fn: fn
    return middleware(logger, tracer, metrics, log_event=False)(inner_fn), tracer


class TestMiddlewareTraceCapture:
    def setup_method(self):
        clear_request_context()

    def teardown_method(self):
        clear_request_context()

    def test_api_middleware_turns_raw_capture_off_and_records_redacted_summaries(self):
        handler, tracer = _traced_handler(api_middleware)
        event = _make_event()
        event["resource"] = "/media/{proxy+}"
        handler(event, _make_lambda_context())

        assert tracer.capture_kwargs == [{"capture_response": False}]
        response = tracer.metadata["handler_response"]
        text = json.dumps(response)
        for leak in ("SENTINEL", "AKIDEXAMPLE", "seg.ts"):
            assert leak not in text
        assert response["status_code"] == 200
        assert response["body"][0]["object_id"] == "o-1"
        assert tracer.metadata["handler_request"]["resource"] == "/media/{proxy+}"

    def test_env_opt_out_drops_the_response_but_keeps_the_request(self, monkeypatch):
        monkeypatch.setenv("POWERTOOLS_TRACER_CAPTURE_RESPONSE", "false")
        handler, tracer = _traced_handler(api_middleware)
        handler(_make_event(), _make_lambda_context())
        assert "handler_response" not in tracer.metadata
        assert "handler_request" in tracer.metadata

    def test_a_failing_metadata_put_never_breaks_the_response(self):
        handler, tracer = _traced_handler(api_middleware)

        def boom(**_kwargs):
            raise RuntimeError("x-ray down")

        tracer.put_metadata = boom
        assert handler(_make_event(), _make_lambda_context())["statusCode"] == 200

    def test_background_middleware_records_only_a_redacted_response(self):
        def worker(event, context):
            return {"result": {"url": _PRESIGNED}, "count": 1}

        handler, tracer = _traced_handler(background_middleware, worker)
        handler({"detail": {}}, _make_lambda_context())

        assert tracer.capture_kwargs == [{"capture_response": False}]
        assert "handler_request" not in tracer.metadata
        text = json.dumps(tracer.metadata["handler_response"])
        assert "SENTINEL" not in text
        assert tracer.metadata["handler_response"]["value"]["count"] == 1

    def test_a_disabled_tracer_builds_no_metadata(self):
        handler, tracer = _traced_handler(api_middleware)
        tracer.disabled = True
        handler(_make_event(), _make_lambda_context())
        assert tracer.metadata == {}

    def test_a_handler_that_asks_keeps_its_answer_out_of_the_trace(self):
        from shared_utilities.trace_capture import BODY_NOT_TRACED, omit_response_body

        shown_once = "shownOnceMarker0123456789abcdefghijklmnopqrstuvwxyz"

        def key_handler(event, context):
            omit_response_body()
            return {
                "statusCode": 200,
                "headers": {"Cache-Control": "no-store"},
                "body": json.dumps({"data": {"name": "eventKey", "value": shown_once}}),
            }

        handler, tracer = _traced_handler(api_middleware, key_handler)
        handler(_make_event(), _make_lambda_context())

        assert shown_once not in json.dumps(tracer.metadata)
        assert tracer.metadata["handler_response"]["body"] == BODY_NOT_TRACED

    def test_the_ask_does_not_carry_into_the_next_invocation(self):
        """A warm container runs one handler after another in the same process."""
        from shared_utilities.trace_capture import omit_response_body

        omit_response_body()  # what an earlier invocation left behind
        handler, tracer = _traced_handler(api_middleware)
        handler(_make_event(), _make_lambda_context())

        assert tracer.metadata["handler_response"]["body"][0]["object_id"] == "o-1"
