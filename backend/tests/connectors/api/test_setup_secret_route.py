"""``POST /connectors/{id}/setup/secret``: make a NEW setup key and answer it once (design A.10).

The real route module and the real ``invoke_worker`` run over a fake repository and a fake
Lambda client that plays the control worker as the contract says. The type is
``fake-landing`` (a throwaway declaration): the route names no connector type.

The marker tests put a known key through the fake worker and search every captured log
record (written by real Powertools loggers), every metric call and every repository call
for it.
"""

from __future__ import annotations

import importlib
import io
import json
import sys
import uuid
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aws_lambda_powertools import Logger

from tests._support import fake_landing

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
CONNECTOR = "11111111-aaaa-bbbb-cccc-000000000001"
OTHER_CONNECTOR = "22222222-aaaa-bbbb-cccc-000000000002"
WORKER = "worker-11111111"

#: A key that is never a placeholder anywhere else: 64 characters, one of a kind.
MARKER = "Mk7Zq9XeventKeyMarkerNeverElsewhere0123456789abcdefghijklmnopqrs"
assert len(MARKER) == 64
UNTIL = 1_797_660_720  # 2026-12-19T06:12:00Z
UNTIL_ISO = "2026-12-19T06:12:00Z"

_BORROWED = ("routes", "routes.manage_toggle", "setup_flow", "provisioning_guard")


def _record(connector_id=CONNECTOR, tenant=TENANT, status="awaiting_setup", **extra):
    return {
        "connector_id": connector_id,
        "tenant_id": tenant,
        "connector_type": fake_landing.FAKE_TYPE,
        "status": status,
        "deployed_version": "1.0.0",
        "lambda_function_name": WORKER,
        "connector_role_arn": "arn:aws:iam::123456789012:role/ml-connector-role",
        "webhook_endpoint_url": "https://api.example.test/hooks/abc",
        "config": {"sourceBucket": "their-bucket", "projectId": "proj-1"},
        **extra,
    }


def _answer(value=MARKER, until=UNTIL, name="eventKey", **changes):
    return {"name": name, "value": value, "previousValidUntil": until, **changes}


def _refusal(status, code, message="refused"):
    return {"ok": False, "error": {"status": status, "code": code, "message": message}}


class _Repo:
    """A tenant-keyed store. It has two reads and NO write: any other call is an error."""

    def __init__(self, *records):
        self.records = {(r["tenant_id"], r["connector_id"]): r for r in records}
        self.calls: list[str] = []

    def get_connector(self, connector_id, tenant_id=None):
        self.calls.append("get_connector")
        return self.records.get((tenant_id, connector_id))

    def get_version_from_catalog(self, connector_type, version):
        self.calls.append("get_version_from_catalog")
        return None


class _FakeWorker:
    """The control worker as a Lambda client: one answer, and every event it was sent."""

    def __init__(self):
        self.events: list[dict] = []
        self.functions: list[str] = []
        self.reply: object = {"ok": True, "result": _answer()}
        self.function_error: str | None = None
        self.raises: Exception | None = None

    def invoke(self, FunctionName, InvocationType, Payload):  # noqa: N803 — boto3's names
        self.functions.append(FunctionName)
        self.events.append(json.loads(Payload))
        if self.raises is not None:
            raise self.raises
        raw = self.reply if isinstance(self.reply, bytes) else json.dumps(self.reply).encode()
        out = {"StatusCode": 200, "Payload": io.BytesIO(raw)}
        if self.function_error:
            out["FunctionError"] = self.function_error
        return out


class _Event:
    """``app.current_event``: ``json_body`` is a property that a test can make raise."""

    def __init__(self, state):
        self._state = state

    @property
    def json_body(self):
        return self._state.read_body()


def _body(response):
    return json.loads(response.body)


@pytest.fixture
def harness(monkeypatch):
    for path in (
        str(sys.modules["connectors"].__path__[0] + "/api"),
        str(sys.modules["connectors"].__path__[0]),
    ):
        monkeypatch.syspath_prepend(path)
    import connectors.api.models as models
    import connectors.domain as domain_pkg

    monkeypatch.setitem(sys.modules, "models", models)
    monkeypatch.setitem(sys.modules, "domain", domain_pkg)
    for name in ("CONNECTOR_TEMPLATE_REPO", "CONNECTOR_TEMPLATE_REF", "AWS_ACCOUNT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    log_stream = io.StringIO()
    # A Powertools logger is looked up by service name and keeps the stream it was first
    # given, so each test needs a name of its own or its stream would stay empty.
    real_logger = Logger(
        service=f"setup-secret-{uuid.uuid4().hex}", stream=log_stream, level="DEBUG"
    )
    state = SimpleNamespace(
        declaration=fake_landing.declaration(),
        repo=_Repo(_record(), _record(OTHER_CONNECTOR, OTHER_TENANT)),
        ctx=SimpleNamespace(tenant_id=TENANT, user_id="user-1"),
        worker=_FakeWorker(),
        log_stream=log_stream,
        body={"name": "eventKey"},
        capture_kwargs=[],
    )

    def capture_method(function=None, **kwargs):
        def apply(f):
            state.capture_kwargs.append((f.__name__, kwargs))
            return f

        return apply if function is None else apply(function)

    handler = ModuleType("handler")
    handler.app = SimpleNamespace(
        get=lambda _p: lambda f: f,
        post=lambda _p: lambda f: f,
        patch=lambda _p: lambda f: f,
        delete=lambda _p: lambda f: f,
        current_event=_Event(state),
    )
    state.read_body = lambda: state.body
    handler.bare_version = lambda v: str(v or "").lstrip("v")
    handler.declaration_for = lambda _item: state.declaration
    handler.logger = real_logger
    handler.metrics = MagicMock()
    handler.provisioner = SimpleNamespace(account_id="999999999999")
    handler.tracer = SimpleNamespace(capture_method=capture_method)
    handler.CONNECTOR_PRESERVE_KEYS = frozenset({"config"})
    handler._to_detail = lambda item: dict(item)
    handler.recording = MagicMock()
    handler.repository = state.repo
    state.handler = handler
    monkeypatch.setitem(sys.modules, "handler", handler)
    for name in (*_BORROWED, "connectors.api.routes.manage_setup"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("connectors.api.routes.manage_setup")
    monkeypatch.setattr(module, "get_current_context", lambda: state.ctx)
    monkeypatch.setattr(module, "repository", state.repo)
    flow = sys.modules["setup_flow"]
    from infra import worker_dispatch

    real_invoke = worker_dispatch.invoke_worker
    monkeypatch.setattr(
        flow,
        "invoke_worker",
        lambda item, action, payload=None: real_invoke(
            item, action, payload, lambda_client=state.worker
        ),
    )
    for target in (flow, worker_dispatch, module):
        monkeypatch.setattr(target, "logger", real_logger)
    state.module = module
    state.metrics = handler.metrics
    yield state
    for name in (*_BORROWED, "connectors.api.routes.manage_setup"):
        sys.modules.pop(name, None)


def _make(state, connector_id=CONNECTOR):
    return state.module.make_setup_secret(connector_id)


def _everything_captured(state) -> str:
    """Every log record, metric call and repository call, as text."""
    return "\n".join(
        [state.log_stream.getvalue(), repr(state.metrics.mock_calls), repr(state.repo.calls)]
    )


def _log_records(state) -> list[dict]:
    return [json.loads(line) for line in state.log_stream.getvalue().splitlines() if line.strip()]


# ------------------------------------------------------------------ the answer


class TestMadeKey:
    def test_it_answers_the_key_once_in_the_data_envelope(self, harness):
        response = _make(harness)

        assert response.status_code == 200
        assert _body(response)["data"] == {
            "name": "eventKey",
            "value": MARKER,
            "previousValidUntil": UNTIL_ISO,
        }

    def test_the_answer_is_not_stored(self, harness):
        assert _make(harness).headers["Cache-Control"] == "no-store"

    def test_the_time_is_iso_utc_with_z_from_the_workers_epoch_seconds(self, harness):
        harness.worker.reply = {"ok": True, "result": _answer(until=86_400)}

        assert _body(_make(harness))["data"]["previousValidUntil"] == "1970-01-02T00:00:00Z"

    def test_the_worker_is_asked_exactly_the_contract_action(self, harness):
        _make(harness)

        assert harness.worker.events == [{"action": "setup_secret", "name": "eventKey"}]
        assert harness.worker.functions == [WORKER]

    @pytest.mark.parametrize("status", ["awaiting_setup", "active", "paused", "error"])
    def test_it_is_allowed_in_every_status_the_other_setup_routes_allow(self, harness, status):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = status

        assert _make(harness).status_code == 200

    @pytest.mark.parametrize("length", [16, 256])
    def test_a_value_at_the_length_limits_is_accepted(self, harness, length):
        harness.worker.reply = {"ok": True, "result": _answer(value="k" * length)}

        assert _body(_make(harness))["data"]["value"] == "k" * length

    def test_it_only_reads_the_connector_and_writes_nothing(self, harness):
        _make(harness)

        assert harness.repo.calls == ["get_connector"]

    def test_the_route_turns_response_capture_off_for_the_tracer(self, harness):
        assert ("make_setup_secret", {"capture_response": False}) in harness.capture_kwargs

    def test_the_route_keeps_its_answer_out_of_the_functions_trace_summary(self, harness):
        """The summary's redactor masks by key name and does not know ``value``."""
        from shared_utilities import trace_capture

        trace_capture.reset_omit_response_body()
        response = _make(harness)
        summary = trace_capture.response_summary(
            {"statusCode": 200, "headers": dict(response.headers), "body": response.body}
        )
        trace_capture.reset_omit_response_body()

        assert MARKER in response.body
        assert MARKER not in json.dumps(summary)
        assert summary["body"] == trace_capture.BODY_NOT_TRACED

    def test_a_refused_request_is_kept_out_of_the_trace_summary_too(self, harness):
        """The ask comes first, so no path of the route can answer without it."""
        from shared_utilities import trace_capture

        trace_capture.reset_omit_response_body()
        harness.repo.records.clear()
        with pytest.raises(Exception):  # noqa: B017, PT011 (the route's own 404)
            _make(harness)
        asked = trace_capture._OMIT_BODY.get()
        trace_capture.reset_omit_response_body()

        assert asked is True

    def test_the_route_never_goes_through_the_idempotency_store_or_any_other_record(self, harness):
        # The idempotency middleware would store the response, key included, in the table.
        import inspect

        source = inspect.getsource(harness.module.make_setup_secret)
        helpers = inspect.getsource(harness.module._audit_secret_request)

        for forbidden in ("idempotency", "store_response", "put_item", "update_item", "publish"):
            assert forbidden not in source + helpers, forbidden


# --------------------------------------------------------------------- tenancy


class TestTenancy:
    def test_another_tenants_connector_is_not_found_and_the_worker_is_not_asked(self, harness):
        with pytest.raises(Exception) as err:
            _make(harness, OTHER_CONNECTOR)

        assert type(err.value).__name__ == "NotFoundError"
        assert harness.worker.events == []

    def test_an_unknown_or_deleted_connector_is_not_found(self, harness):
        with pytest.raises(Exception) as err:
            _make(harness, "33333333-aaaa-bbbb-cccc-000000000003")

        assert type(err.value).__name__ == "NotFoundError"
        assert harness.worker.events == []

    def test_the_tenant_comes_from_the_request_context_not_the_body(self, harness):
        harness.body = {
            "name": "eventKey",
            "tenantId": OTHER_TENANT,
            "connectorId": OTHER_CONNECTOR,
        }

        assert _make(harness).status_code == 200
        assert harness.worker.events == [{"action": "setup_secret", "name": "eventKey"}]

    def test_the_other_tenant_can_make_its_own_key_and_not_the_first_ones(self, harness):
        harness.ctx = SimpleNamespace(tenant_id=OTHER_TENANT, user_id="user-2")

        assert _make(harness, OTHER_CONNECTOR).status_code == 200
        with pytest.raises(Exception) as err:
            _make(harness, CONNECTOR)
        assert type(err.value).__name__ == "NotFoundError"
        assert len(harness.worker.events) == 1


# --------------------------------------------------------------------- refusals


class TestRefusals:
    def test_a_type_without_setup_is_409_setup_not_supported(self, harness):
        harness.declaration = fake_landing.without_setup()

        response = _make(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"
        assert harness.worker.events == []

    @pytest.mark.parametrize(
        "body",
        [
            {"name": "notDeclared"},
            {"name": ""},
            {"name": None},
            {"name": 7},
            {"name": ["eventKey"]},
            {},
            {"nom": "eventKey"},
            None,
            [],
            "eventKey",
            ["eventKey"],
        ],
    )
    def test_no_usable_name_is_409_setup_not_supported(self, harness, body):
        harness.body = body

        response = _make(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"
        assert harness.worker.events == []

    def test_a_name_is_compared_exactly(self, harness):
        harness.body = {"name": "EVENTKEY"}

        assert _make(harness).status_code == 409
        assert harness.worker.events == []

    def test_a_body_that_is_not_json_is_400(self, harness):
        def broken():
            raise json.JSONDecodeError("bad", "{", 0)

        harness.read_body = broken

        response = _make(harness)

        assert response.status_code == 400
        assert _body(response)["error"]["code"] == "VALIDATION_ERROR"
        assert harness.worker.events == []

    def test_a_connector_being_built_is_409_connector_provisioning(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = "provisioning"

        response = _make(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "CONNECTOR_PROVISIONING"
        assert harness.worker.events == []

    def test_the_workers_busy_refusal_is_409_setup_secret_busy(self, harness):
        harness.worker.reply = _refusal(409, "SETUP_SECRET_BUSY", "wait")

        response = _make(harness)

        assert response.status_code == 409
        error = _body(response)["error"]
        assert error["code"] == "SETUP_SECRET_BUSY"
        assert "less than a minute ago" in error["message"]
        assert "value" not in _body(response).get("data", {})

    def test_the_workers_not_supported_refusal_is_passed_on(self, harness):
        harness.worker.reply = _refusal(409, "SETUP_NOT_SUPPORTED")

        response = _make(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"

    @pytest.mark.parametrize(
        "reply",
        [
            _refusal(500, "BOOM"),
            _refusal(409, "SOMETHING_ELSE"),
            _refusal(404, "SETUP_SECRET_BUSY"),
        ],
    )
    def test_any_other_refusal_is_the_setup_checks_worker_error(self, harness, reply):
        harness.worker.reply = reply

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_WORKER_ERROR"

    def test_a_worker_that_raised_is_the_setup_checks_worker_error(self, harness):
        harness.worker.function_error = "Unhandled"
        harness.worker.reply = {"errorMessage": MARKER, "errorType": "Boom"}

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_WORKER_ERROR"
        assert MARKER not in response.body
        assert MARKER not in _everything_captured(harness)

    def test_a_worker_that_cannot_be_reached_is_the_setup_checks_worker_error(self, harness):
        harness.worker.raises = RuntimeError("no route")

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_WORKER_ERROR"

    def test_a_connector_with_no_worker_yet_is_the_setup_checks_worker_error(self, harness):
        del harness.repo.records[(TENANT, CONNECTOR)]["lambda_function_name"]

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_WORKER_ERROR"
        assert harness.worker.events == []

    @pytest.mark.parametrize(
        "answer",
        [
            {"name": "eventKey", "value": MARKER},
            _answer(extra="x"),
            _answer(name="other"),
            _answer(name=None),
            _answer(value="short-15-chars!"),
            _answer(value="k" * 257),
            _answer(value=None),
            _answer(value=12345678901234567890),
            _answer(value=["a" * 20]),
            _answer(until=1.5),
            _answer(until=float(UNTIL)),
            _answer(until=True),
            _answer(until=str(UNTIL)),
            _answer(until=None),
            _answer(until=0),
            _answer(until=-1),
            _answer(until=253_402_300_800),
            [_answer()],
            "text",
            None,
        ],
    )
    def test_a_wrong_shape_is_the_setup_checks_answer_invalid_and_is_not_logged(
        self, harness, answer
    ):
        harness.worker.reply = {"ok": True, "result": answer}

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_ANSWER_INVALID"
        assert MARKER not in response.body
        assert MARKER not in _everything_captured(harness)

    def test_an_answer_that_is_not_an_envelope_is_the_setup_checks_worker_error(self, harness):
        harness.worker.reply = b"not json"

        response = _make(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_WORKER_ERROR"


# ------------------------------------------------- the value is in nothing else


class TestTheValueIsInNothingElse:
    def test_the_marker_is_in_the_response_body_and_nowhere_else(self, harness):
        response = _make(harness)

        assert MARKER in response.body
        captured = _everything_captured(harness)
        assert MARKER not in captured
        # The search is not vacuous: the audit line is in the captured log text.
        assert "Connector setup secret requested" in harness.log_stream.getvalue()

    def test_the_marker_is_in_no_log_record_whatever_the_level(self, harness):
        _make(harness)

        for record in _log_records(harness):
            assert MARKER not in json.dumps(record), record

    def test_the_marker_is_in_no_metric(self, harness):
        _make(harness)

        assert harness.metrics.add_metric.call_count == 1
        assert MARKER not in repr(harness.metrics.mock_calls)

    def test_the_marker_is_in_no_repository_call(self, harness):
        _make(harness)

        assert MARKER not in repr(harness.repo.calls)
        assert not hasattr(harness.repo, "put_connector")

    def test_a_parsed_answer_does_not_show_the_value_in_its_repr(self, harness):
        from connectors.domain.setup_secret import parse_setup_secret

        parsed = parse_setup_secret(_answer(), expected_name="eventKey")

        assert MARKER not in repr(parsed)
        assert MARKER not in str(parsed)

    def test_a_refusal_after_a_made_key_carries_no_value(self, harness):
        harness.worker.reply = _refusal(409, "SETUP_SECRET_BUSY", MARKER)

        response = _make(harness)

        assert MARKER not in response.body
        assert MARKER not in _everything_captured(harness)


# ------------------------------------------------------------------ audit + metric


class TestAudit:
    def _audit(self, state):
        return [r for r in _log_records(state) if r.get("audit") == "connector_setup_secret"]

    def test_one_line_says_who_asked_which_connector_and_name_and_the_outcome(self, harness):
        _make(harness)

        (line,) = self._audit(harness)
        assert (line["user_id"], line["tenant_id"], line["connector_id"]) == (
            "user-1",
            TENANT,
            CONNECTOR,
        )
        assert (line["secret_name"], line["outcome"]) == ("eventKey", "made")

    def test_a_busy_refusal_is_audited_with_its_outcome(self, harness):
        harness.worker.reply = _refusal(409, "SETUP_SECRET_BUSY")

        _make(harness)

        (line,) = self._audit(harness)
        assert line["outcome"] == "setup_secret_busy"

    def test_a_name_that_is_not_declared_is_not_copied_into_the_log(self, harness):
        harness.body = {"name": "typed-by-the-caller"}

        _make(harness)

        (line,) = self._audit(harness)
        assert line.get("secret_name") is None
        assert "typed-by-the-caller" not in harness.log_stream.getvalue()

    def test_one_count_metric_per_request(self, harness):
        _make(harness)

        harness.metrics.add_metric.assert_called_once()
        assert harness.metrics.add_metric.call_args.kwargs["name"] == "CreateConnectorSetupSecret"
