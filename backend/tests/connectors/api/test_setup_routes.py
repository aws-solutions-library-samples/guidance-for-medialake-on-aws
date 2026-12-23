"""``GET /connectors/{id}/setup`` and ``POST /connectors/{id}/setup/check``.

The real route module runs over a fake repository. The type is ``fake-landing`` (a
throwaway declaration): the routes name no connector type.
"""

from __future__ import annotations

import importlib
import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests._support import fake_landing

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
CONNECTOR = "11111111-aaaa-bbbb-cccc-000000000001"
OTHER_CONNECTOR = "22222222-aaaa-bbbb-cccc-000000000002"

_BORROWED = ("routes", "routes.manage_toggle", "setup_flow", "provisioning_guard")


def _record(connector_id=CONNECTOR, tenant=TENANT, status="awaiting_setup", **extra):
    return {
        "connector_id": connector_id,
        "tenant_id": tenant,
        "connector_type": fake_landing.FAKE_TYPE,
        "status": status,
        "deployed_version": "1.0.0",
        "lambda_function_name": f"worker-{connector_id[:8]}",
        "connector_role_arn": "arn:aws:iam::123456789012:role/ml-connector-role",
        "webhook_endpoint_url": "https://api.example.test/hooks/abc",
        "config": {"sourceBucket": "their-bucket", "projectId": "proj-1"},
        **extra,
    }


def _answer(*checks, ok=None):
    rows = [
        {"name": n, "status": s, "code": "" if s == "pass" else "X", "message": "m"}
        for n, s in checks
    ]
    return {"ok": all(s != "fail" for _n, s in checks) if ok is None else ok, "checks": rows}


PASS = _answer(("signin", "pass"), ("read", "pass"), ("events", "pass"))
WARN = _answer(("signin", "pass"), ("read", "pass"), ("events", "warn"))
FAIL = _answer(("signin", "pass"), ("read", "fail"))


def _body(response):
    return json.loads(response.body)


class _Repo:
    """A tenant-keyed store: another tenant's connector is simply not there."""

    def __init__(self, *records):
        self.records = {(r["tenant_id"], r["connector_id"]): r for r in records}

    def get_connector(self, connector_id, tenant_id=None):
        return self.records.get((tenant_id, connector_id))

    def get_version_from_catalog(self, connector_type, version):
        return CATALOG.get((connector_type, version))


ARTIFACT_BUCKET = "artifacts-bucket"
WORKER_KEY = "connectors/fake-landing/1.0.0/abc123/handler.zip"
TEMPLATE_KEY = "connectors/fake-landing/1.0.0/abc123/customer/template.json"
CATALOG = {
    ("fake-landing", "1.0.0"): SimpleNamespace(s3_bucket=ARTIFACT_BUCKET, s3_key=WORKER_KEY),
}

ARM_TEMPLATE = {
    "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
    "contentVersion": "1.0.0.0",
    "parameters": {
        "issuer": {"type": "string"},
        "eventKey": {"type": "securestring"},
        "unrelated": {"type": "string", "defaultValue": "keep"},
    },
    "resources": [],
}


class _Body:
    def __init__(self, data: bytes):
        self._data = data

    def read(self, amount=-1):
        return self._data if amount is None or amount < 0 else self._data[:amount]


class _FakeS3:
    """Holds objects by (bucket, key); a missing key is the store's 404."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.fail_with: str | None = None
        self.calls: list[tuple[str, str, str]] = []

    def _check(self, op, bucket, key):
        from botocore.exceptions import ClientError

        self.calls.append((op, bucket, key))
        if self.fail_with:
            raise ClientError({"Error": {"Code": self.fail_with, "Message": "x"}}, op)
        if (bucket, key) not in self.objects:
            raise ClientError({"Error": {"Code": "404" if op == "HeadObject" else "NoSuchKey"}}, op)

    def head_object(self, Bucket, Key):
        self._check("HeadObject", Bucket, Key)
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def get_object(self, Bucket, Key):
        self._check("GetObject", Bucket, Key)
        return {"Body": _Body(self.objects[(Bucket, Key)])}

    def publish(self, document, key=TEMPLATE_KEY):
        raw = document if isinstance(document, bytes) else json.dumps(document).encode()
        self.objects[(ARTIFACT_BUCKET, key)] = raw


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

    state = SimpleNamespace(
        declaration=fake_landing.declaration(),
        repo=_Repo(_record(), _record(OTHER_CONNECTOR, OTHER_TENANT)),
        ctx=SimpleNamespace(tenant_id=TENANT, user_id="user-1"),
    )
    handler = ModuleType("handler")
    handler.app = SimpleNamespace(
        get=lambda _p: lambda f: f,
        post=lambda _p: lambda f: f,
        patch=lambda _p: lambda f: f,
        delete=lambda _p: lambda f: f,
    )
    handler.bare_version = lambda v: str(v or "").lstrip("v")
    handler.declaration_for = lambda _item: state.declaration
    handler.logger = MagicMock()
    handler.metrics = MagicMock()
    handler.provisioner = SimpleNamespace(account_id="999999999999")
    handler.tracer = SimpleNamespace(
        capture_method=lambda f=None, **_kw: f if f is not None else (lambda g: g)
    )
    handler.CONNECTOR_PRESERVE_KEYS = frozenset({"config"})
    handler._to_detail = lambda item: dict(item)
    handler.recording = MagicMock()
    handler.repository = state.repo
    # The setup routes read the repository through ``handler.repository``.
    state.handler = handler
    monkeypatch.setitem(sys.modules, "handler", handler)
    for name in (*_BORROWED, "connectors.api.routes.manage_setup"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("connectors.api.routes.manage_setup")
    monkeypatch.setattr(module, "get_current_context", lambda: state.ctx)
    monkeypatch.setattr(module, "repository", state.repo)
    state.module = module
    # No test here reaches SSM: a deployment fact comes from ``state.parameters`` (empty
    # unless a test fills it) when the environment does not name it.
    state.parameters = {}
    facts = sys.modules[module.outbound_oidc_issuer_url.__module__]
    monkeypatch.setattr(facts, "read_parameter", lambda name: state.parameters.get(name, ""))
    state.invoke = MagicMock(return_value=PASS)
    monkeypatch.setattr(sys.modules["setup_flow"], "invoke_worker", state.invoke)
    state.s3 = _FakeS3()
    monkeypatch.setattr(sys.modules["setup_flow"], "s3_client", lambda: state.s3)
    state.toggle = MagicMock(return_value=SimpleNamespace(status_code=200))
    monkeypatch.setattr(module, "toggle_record", state.toggle)
    # The first count (E19) is the sync route's code path: its own tests are in
    # ``test_landing_end_to_end``. Here the route is only asked to start it, and what it
    # answers is passed on.
    state.start_count = MagicMock(return_value=None)
    monkeypatch.setattr(module, "_start_first_count", state.start_count)
    yield state
    for name in (*_BORROWED, "connectors.api.routes.manage_setup"):
        sys.modules.pop(name, None)


def _setup(state, connector_id=CONNECTOR):
    return state.module.get_setup(connector_id)


def _check(state, connector_id=CONNECTOR):
    return state.module.check_setup(connector_id)


# --------------------------------------------------------------------------- GET /setup


class TestGetSetup:
    def test_it_serves_the_view_built_from_the_declaration(self, harness):
        response = _setup(harness)

        assert response.status_code == 200
        data = _body(response)["data"]
        assert data["provider"] == "gcs"
        assert data["kind"] == "git"
        assert data["template"] == {
            "repo": "aws-solutions-library-samples/guidance-for-medialake-on-aws",
            "path": "extensions/connectors/fake-landing/1.0.0/customer/",
            "ref": "v2-beta",
        }
        assert {v["name"]: v["value"] for v in data["values"]} == {
            "aws_account_id": "999999999999",
            "bucket_name": "their-bucket",
            "endpoint": "https://api.example.test/hooks/abc",
        }
        assert data["secrets"] == ["eventKey"]
        assert data["outputs"] == [
            {"name": "clientId", "set": False},
            {"name": "audience", "set": False},
        ]
        assert data["pack"]["name"] == "medialake_setup"

    def test_the_template_repository_and_ref_come_from_the_environment(self, harness, monkeypatch):
        monkeypatch.setenv("CONNECTOR_TEMPLATE_REPO", "example/repo")
        monkeypatch.setenv("CONNECTOR_TEMPLATE_REF", "v9")

        template = _body(_setup(harness))["data"]["template"]

        assert (template["repo"], template["ref"]) == ("example/repo", "v9")

    def test_an_output_the_customer_typed_back_is_marked_set(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["config"]["clientId"] = "abc"

        outputs = _body(_setup(harness))["data"]["outputs"]

        assert outputs == [{"name": "clientId", "set": True}, {"name": "audience", "set": False}]

    def test_a_secret_is_never_in_the_view(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["webhook_key"] = "super-secret-key"

        assert "super-secret-key" not in _setup(harness).body

    def test_another_tenants_connector_is_not_found(self, harness):
        with pytest.raises(Exception) as err:
            _setup(harness, OTHER_CONNECTOR)

        assert type(err.value).__name__ == "NotFoundError"

    def test_a_type_without_setup_is_a_409(self, harness):
        harness.declaration = fake_landing.without_setup()

        response = _setup(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"

    def _needs_issuer(self, harness):
        setup = {
            **fake_landing.TEMPLATE["setup"],
            "values": [{"name": "issuer", "from": "oidc_issuer_url"}],
        }
        harness.declaration = fake_landing.declaration(setup=setup)

    def test_the_issuer_comes_from_the_deployment_environment(self, harness, monkeypatch):
        self._needs_issuer(harness)
        monkeypatch.setenv("OUTBOUND_OIDC_ISSUER_URL", "https://abc.tokens.sts.global.api.aws")

        response = _setup(harness)

        assert response.status_code == 200
        values = _body(response)["data"]["values"]
        assert values == [{"name": "issuer", "value": "https://abc.tokens.sts.global.api.aws"}]

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "   ",
            "http://abc.example.test",
            "abc.example.test",
            "https://",
            "https://a b.example.test",
            "https://" + "a" * 510,
        ],
    )
    def test_no_issuer_or_a_malformed_one_is_a_409_that_says_federation_is_off(
        self, harness, monkeypatch, bad
    ):
        self._needs_issuer(harness)
        monkeypatch.setenv("OUTBOUND_OIDC_ISSUER_URL", bad)

        response = _setup(harness)

        assert response.status_code == 409
        error = _body(response)["error"]
        assert error["code"] == "SETUP_UNAVAILABLE"
        assert "has not turned on AWS outbound identity federation" in error["message"]

    def test_an_unset_issuer_variable_is_a_409(self, harness, monkeypatch):
        self._needs_issuer(harness)
        monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL", raising=False)

        assert _setup(harness).status_code == 409

    def test_the_issuer_comes_from_the_deployments_parameter(self, harness, monkeypatch):
        """A deployed function has no issuer variable: the stack writes a parameter."""
        self._needs_issuer(harness)
        monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL", raising=False)
        monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
        monkeypatch.setenv("ENVIRONMENT", "dev")
        harness.parameters["/ml2/dev/connectors/outbound-oidc-issuer"] = (
            "https://abc.tokens.sts.global.api.aws"
        )

        response = _setup(harness)

        assert response.status_code == 200
        values = _body(response)["data"]["values"]
        assert values == [{"name": "issuer", "value": "https://abc.tokens.sts.global.api.aws"}]

    def test_a_malformed_parameter_is_a_409_too(self, harness, monkeypatch):
        self._needs_issuer(harness)
        monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL", raising=False)
        monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
        monkeypatch.setenv("ENVIRONMENT", "dev")
        harness.parameters["/ml2/dev/connectors/outbound-oidc-issuer"] = "http://not-https.test"

        assert _setup(harness).status_code == 409

    def test_a_type_that_does_not_use_the_issuer_is_served_without_it(self, harness, monkeypatch):
        monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL", raising=False)

        assert _setup(harness).status_code == 200

    def test_an_issuer_of_exactly_512_characters_is_served(self, harness, monkeypatch):
        self._needs_issuer(harness)
        issuer = "https://" + "a" * 504
        assert len(issuer) == 512
        monkeypatch.setenv("OUTBOUND_OIDC_ISSUER_URL", issuer)

        assert _setup(harness).status_code == 200

    def test_a_fact_the_connector_does_not_have_yet_is_a_409(self, harness):
        del harness.repo.records[(TENANT, CONNECTOR)]["webhook_endpoint_url"]

        response = _setup(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_UNAVAILABLE"


# ------------------------------------------------------------ GET /setup/template

ISSUER = "https://abc.tokens.sts.global.api.aws"


def _file_declaration(**setup_changes):
    setup = {
        "kind": "file",
        "path": "customer/template.json",
        "values": [
            {"name": "issuer", "from": "oidc_issuer_url"},
            {"name": "unrelatedValue", "from": "connector_short_id"},
        ],
        "secrets": [{"name": "eventKey", "from": "webhook_key"}],
        "outputs": ["clientId"],
        **setup_changes,
    }
    return fake_landing.declaration(setup=setup)


@pytest.fixture
def file_kind(harness, monkeypatch):
    """A connector whose type has a ``file`` setup, a published template and the issuer set."""
    harness.declaration = _file_declaration(
        values=[
            {"name": "issuer", "from": "oidc_issuer_url"},
            {"name": "endpoint", "from": "endpoint_url"},
        ]
    )
    harness.s3.publish(
        {
            **ARM_TEMPLATE,
            "parameters": {**ARM_TEMPLATE["parameters"], "endpoint": {"type": "string"}},
        }
    )
    monkeypatch.setenv("OUTBOUND_OIDC_ISSUER_URL", ISSUER)
    return harness


def _template(state, connector_id=CONNECTOR):
    return state.module.get_setup_template(connector_id)


def _document(response):
    return json.loads(response.body)


class TestGetSetupTemplate:
    def test_it_serves_the_template_with_the_declared_values_as_defaults(self, file_kind):
        response = _template(file_kind)

        assert response.status_code == 200
        parameters = _document(response)["parameters"]
        assert parameters["issuer"] == {"type": "string", "defaultValue": ISSUER}
        assert parameters["endpoint"]["defaultValue"] == "https://api.example.test/hooks/abc"
        assert parameters["unrelated"] == {"type": "string", "defaultValue": "keep"}

    def test_the_answer_is_the_document_itself_not_an_envelope(self, file_kind):
        document = _document(_template(file_kind))

        assert "data" not in document and "meta" not in document
        assert document["contentVersion"] == "1.0.0.0"

    def test_it_is_a_json_download_that_is_not_stored(self, file_kind):
        response = _template(file_kind)

        assert response.content_type == "application/json"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Content-Disposition"] == (
            'attachment; filename="medialake-fake-landing-11111111.json"'
        )

    def test_it_reads_the_published_object_of_the_connectors_deployed_version(self, file_kind):
        _template(file_kind)

        assert ("GetObject", ARTIFACT_BUCKET, TEMPLATE_KEY) in file_kind.s3.calls

    def test_the_secret_parameter_has_no_default_and_no_key_is_in_the_answer(self, file_kind):
        record = file_kind.repo.records[(TENANT, CONNECTOR)]
        record["webhook_key"] = "super-secret-key"
        record["config"]["eventKey"] = "another-secret"

        response = _template(file_kind)

        assert response.status_code == 200
        assert "defaultValue" not in _document(response)["parameters"]["eventKey"]
        assert "super-secret-key" not in response.body
        assert "another-secret" not in response.body

    def test_a_default_the_published_file_holds_on_a_secret_is_removed(self, file_kind):
        document = json.loads(json.dumps(ARM_TEMPLATE))
        document["parameters"]["endpoint"] = {"type": "string"}
        document["parameters"]["eventKey"]["defaultValue"] = "baked-in-secret"
        file_kind.s3.publish(document)

        response = _template(file_kind)

        assert "baked-in-secret" not in response.body

    def test_an_unknown_extra_parameter_in_the_file_is_left_alone(self, file_kind):
        document = json.loads(json.dumps(ARM_TEMPLATE))
        document["parameters"]["endpoint"] = {"type": "string"}
        document["parameters"]["brandNew"] = {"type": "string", "defaultValue": "x"}
        file_kind.s3.publish(document)

        parameters = _document(_template(file_kind))["parameters"]

        assert parameters["brandNew"] == {"type": "string", "defaultValue": "x"}

    def test_another_tenants_connector_is_not_found_and_nothing_is_read(self, file_kind):
        with pytest.raises(Exception) as err:
            _template(file_kind, OTHER_CONNECTOR)

        assert type(err.value).__name__ == "NotFoundError"
        assert file_kind.s3.calls == []

    def test_a_type_without_setup_is_a_409(self, file_kind):
        file_kind.declaration = fake_landing.without_setup()

        response = _template(file_kind)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"

    def test_a_git_kind_is_a_409_and_reads_nothing(self, file_kind):
        file_kind.declaration = fake_landing.declaration()

        response = _template(file_kind)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"
        assert file_kind.s3.calls == []

    def test_no_issuer_is_the_same_409_as_the_view(self, file_kind, monkeypatch):
        monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL")

        response = _template(file_kind)

        assert response.status_code == 409
        error = _body(response)["error"]
        assert error["code"] == "SETUP_UNAVAILABLE"
        assert "has not turned on AWS outbound identity federation" in error["message"]

    def test_a_fact_the_connector_does_not_have_yet_is_a_409(self, file_kind):
        del file_kind.repo.records[(TENANT, CONNECTOR)]["webhook_endpoint_url"]

        response = _template(file_kind)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_UNAVAILABLE"

    def test_a_version_that_published_no_template_is_a_409(self, file_kind):
        del file_kind.s3.objects[(ARTIFACT_BUCKET, TEMPLATE_KEY)]

        response = _template(file_kind)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_UNAVAILABLE"

    def test_a_template_without_a_declared_parameter_is_a_500_with_a_stable_code(self, file_kind):
        file_kind.s3.publish(ARM_TEMPLATE)  # no "endpoint" parameter

        response = _template(file_kind)

        assert response.status_code == 500
        assert _body(response)["error"]["code"] == "SETUP_TEMPLATE_INVALID"
        assert file_kind.module.logger.error.called

    def test_a_value_aimed_at_a_secure_parameter_is_a_500(self, file_kind):
        file_kind.declaration = _file_declaration(
            values=[{"name": "eventKey", "from": "oidc_issuer_url"}],
            secrets=[{"name": "otherKey", "from": "webhook_key"}],
        )

        response = _template(file_kind)

        assert response.status_code == 500
        assert _body(response)["error"]["code"] == "SETUP_TEMPLATE_INVALID"

    def test_a_template_that_is_not_json_is_a_500(self, file_kind):
        file_kind.s3.publish(b"parameters: {}")

        response = _template(file_kind)

        assert response.status_code == 500
        assert _body(response)["error"]["code"] == "SETUP_TEMPLATE_INVALID"

    def test_a_template_over_256_kb_is_a_500(self, file_kind):
        file_kind.s3.publish(b'{"parameters": {}, "pad": "' + b"a" * (256 * 1024) + b'"}')

        response = _template(file_kind)

        assert response.status_code == 500
        assert _body(response)["error"]["code"] == "SETUP_TEMPLATE_INVALID"

    def test_an_object_store_failure_is_a_502(self, file_kind):
        file_kind.s3.fail_with = "InternalError"

        response = _template(file_kind)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_TEMPLATE_READ_FAILED"

    def test_the_file_name_holds_nothing_outside_a_safe_set(self, file_kind):
        file_kind.repo.records[(TENANT, CONNECTOR)]["connector_type"] = "fake-landing"
        name = file_kind.module._download_name({"connector_type": 'a"b/../c'}, "1111 1111")

        assert name == "medialake-a-b-..-c-1111-1111.json"


class TestCustomerTemplateKey:
    def test_the_file_sits_beside_the_worker_package(self, harness):
        key = sys.modules["setup_flow"].customer_template_key(WORKER_KEY)

        assert key == TEMPLATE_KEY

    @pytest.mark.parametrize(
        "worker_key",
        ["handler.zip", "other/t/1.0.0/h/handler.zip", "connectors/../x/handler.zip", ""],
    )
    def test_a_key_outside_the_artifacts_prefix_has_no_template(self, harness, worker_key):
        assert sys.modules["setup_flow"].customer_template_key(worker_key) is None


class TestSetupViewDownloadFlag:
    def test_a_published_template_makes_the_view_a_download(self, file_kind):
        data = _body(_setup(file_kind))["data"]

        assert data["kind"] == "file"
        assert data["template"] == {"download": True}
        assert data["secrets"] == ["eventKey"]
        assert ("HeadObject", ARTIFACT_BUCKET, TEMPLATE_KEY) in file_kind.s3.calls

    def test_no_published_template_means_no_download(self, file_kind):
        del file_kind.s3.objects[(ARTIFACT_BUCKET, TEMPLATE_KEY)]

        assert _body(_setup(file_kind))["data"]["template"] == {"download": False}

    def test_an_object_store_failure_means_no_download_not_an_error(self, file_kind):
        file_kind.s3.fail_with = "InternalError"

        response = _setup(file_kind)

        assert response.status_code == 200
        assert _body(response)["data"]["template"] == {"download": False}

    def test_a_git_kind_never_looks_at_the_object_store(self, harness):
        _setup(harness)

        assert harness.s3.calls == []


# --------------------------------------------------------------------- POST /setup/check


class TestCheckSetup:
    def test_a_pass_activates_an_awaiting_connector_through_the_resume_path(self, harness):
        response = _check(harness)

        assert response.status_code == 200
        data = _body(response)["data"]
        assert data["passed"] is True
        assert data["status"] == "active"
        assert [c["name"] for c in data["checks"]] == ["signin", "read", "events"]
        harness.toggle.assert_called_once()
        assert harness.toggle.call_args.args[0]["connector_id"] == CONNECTOR
        assert harness.toggle.call_args.kwargs == {
            "tenant_id": TENANT,
            "user_id": "user-1",
            "enabled": True,
        }

    def test_an_activation_starts_the_first_count_for_this_connector_and_tenant(self, harness):
        _check(harness)

        harness.start_count.assert_called_once_with(CONNECTOR, TENANT)

    def test_a_count_that_could_not_start_is_a_warning_row_and_the_connector_is_active(
        self, harness
    ):
        from connectors.domain.setup_check import SetupCheck

        harness.start_count.return_value = SetupCheck("count", "warn", "COUNT_NOT_STARTED", "m")

        data = _body(_check(harness))["data"]

        assert (data["passed"], data["status"]) == (True, "active")
        assert data["checks"][-1] == {
            "name": "count",
            "status": "warn",
            "code": "COUNT_NOT_STARTED",
            "message": "m",
        }
        harness.toggle.assert_called_once()

    def test_a_failure_starts_no_count(self, harness):
        harness.invoke.return_value = FAIL

        _check(harness)

        harness.start_count.assert_not_called()

    def test_a_refused_activation_starts_no_count(self, harness):
        harness.toggle.return_value = SimpleNamespace(status_code=409)

        response = _check(harness)

        assert response.status_code == 409
        harness.start_count.assert_not_called()

    def test_a_check_on_an_active_connector_starts_no_count(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = "active"

        data = _body(_check(harness))["data"]

        assert data["status"] == "active"
        harness.toggle.assert_not_called()
        harness.start_count.assert_not_called()

    def test_a_setup_type_without_a_landing_bucket_starts_no_count(self, harness):
        harness.declaration = fake_landing.declaration(landing_bucket=None)
        assert harness.declaration.setup is not None and harness.declaration.landing_bucket is None

        data = _body(_check(harness))["data"]

        assert data["status"] == "active"
        harness.start_count.assert_not_called()

    def test_the_check_asks_the_worker_check_setup_action(self, harness):
        _check(harness)

        item, action = harness.invoke.call_args.args
        assert action == "check_setup"
        assert item["connector_id"] == CONNECTOR

    def test_a_warning_does_not_block_activation(self, harness):
        harness.invoke.return_value = WARN

        data = _body(_check(harness))["data"]

        assert (data["passed"], data["status"]) == (True, "active")
        harness.toggle.assert_called_once()

    def test_a_failure_changes_nothing(self, harness):
        harness.invoke.return_value = FAIL

        response = _check(harness)

        assert response.status_code == 200
        data = _body(response)["data"]
        assert (data["passed"], data["status"]) == (False, "awaiting_setup")
        assert data["checks"][1] == {"name": "read", "status": "fail", "code": "X", "message": "m"}
        harness.toggle.assert_not_called()

    def test_an_active_connector_is_only_reported_on(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = "active"

        data = _body(_check(harness))["data"]

        assert (data["passed"], data["status"]) == (True, "active")
        harness.toggle.assert_not_called()

    def test_an_active_connector_that_drifted_reports_the_failure_and_stays_active(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = "active"
        harness.invoke.return_value = FAIL

        data = _body(_check(harness))["data"]

        assert (data["passed"], data["status"]) == (False, "active")
        harness.toggle.assert_not_called()

    def test_a_worker_error_is_a_502_and_changes_nothing(self, harness):
        # The bare name the Lambda runtime (and ``setup_flow``) uses, not ``connectors.infra``.
        from infra.worker_dispatch import WorkerCallFailed

        harness.invoke.side_effect = WorkerCallFailed(504, "WORKER_TIMEOUT", "slow")

        response = _check(harness)

        assert response.status_code == 502
        error = _body(response)["error"]
        assert error["code"] == "SETUP_CHECK_WORKER_ERROR"
        assert error["details"] == [{"field": "worker", "message": "WORKER_TIMEOUT"}]
        harness.toggle.assert_not_called()

    @pytest.mark.parametrize(
        "answer",
        [
            None,
            "ok",
            {"ok": True},
            {"ok": True, "checks": []},
            {"ok": True, "checks": [{"name": "a", "status": "pass"}]},
            # ``ok`` contradicting its checks must never pass a connector.
            _answer(("read", "fail"), ok=True),
        ],
    )
    def test_a_malformed_answer_is_a_502_and_changes_nothing(self, harness, answer):
        harness.invoke.return_value = answer

        response = _check(harness)

        assert response.status_code == 502
        assert _body(response)["error"]["code"] == "SETUP_CHECK_ANSWER_INVALID"
        harness.toggle.assert_not_called()

    def test_a_refused_activation_is_answered_as_it_was_and_claims_no_status(self, harness):
        refused = SimpleNamespace(status_code=409, body="{}")
        harness.toggle.return_value = refused

        assert _check(harness) is refused

    def test_another_tenants_connector_is_not_found_and_its_worker_is_not_asked(self, harness):
        with pytest.raises(Exception) as err:
            _check(harness, OTHER_CONNECTOR)

        assert type(err.value).__name__ == "NotFoundError"
        harness.invoke.assert_not_called()
        harness.toggle.assert_not_called()

    def test_each_connector_asks_its_own_worker(self, harness):
        second = _record(OTHER_CONNECTOR, TENANT)
        harness.repo.records[(TENANT, OTHER_CONNECTOR)] = second

        _check(harness, OTHER_CONNECTOR)

        item = harness.invoke.call_args.args[0]
        assert item["lambda_function_name"] == f"worker-{OTHER_CONNECTOR[:8]}"
        assert item["lambda_function_name"] != f"worker-{CONNECTOR[:8]}"

    def test_a_type_without_setup_is_a_409_and_asks_no_worker(self, harness):
        harness.declaration = fake_landing.without_setup()

        response = _check(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "SETUP_NOT_SUPPORTED"
        harness.invoke.assert_not_called()

    def test_a_connector_still_provisioning_is_refused(self, harness):
        harness.repo.records[(TENANT, CONNECTOR)]["status"] = "provisioning"

        response = _check(harness)

        assert response.status_code == 409
        assert _body(response)["error"]["code"] == "CONNECTOR_PROVISIONING"
        harness.invoke.assert_not_called()
        harness.toggle.assert_not_called()


def test_activation_is_the_code_a_resume_runs():
    """The check calls ``manage_toggle.toggle_record``, the function ``POST /enable`` ends in."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "src" / "connectors" / "api" / "routes"
    setup = ast.parse((root / "manage_setup.py").read_text())
    imported = [
        alias.name
        for node in ast.walk(setup)
        if isinstance(node, ast.ImportFrom) and node.module == "routes.manage_toggle"
        for alias in node.names
    ]
    assert imported == ["toggle_record"]
    toggle = ast.parse((root / "manage_toggle.py").read_text())
    calls = [
        node.func.id
        for fn in ast.walk(toggle)
        if isinstance(fn, ast.FunctionDef) and fn.name == "_toggle_connector"
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "toggle_record" in calls
