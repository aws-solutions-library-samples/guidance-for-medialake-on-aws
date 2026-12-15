"""The post-deploy smoke check's decision logic.

Two things are worth pinning. The exit code must fail on ``error`` and not on
``unknown``, because a check that fails on "we do not know" gets skipped and then
protects nothing. And a fault in the *check itself* — an unreachable API, a 500 from
the self-test route — must not be reported as the domain's band, because that would
turn a broken smoke check into a false accusation against a working service.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "post-deploy-health-check.py"


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("post_deploy_health_check", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(domain: str, band: str) -> dict:
    return {"domain": domain, "band": band}


class TestExitCode:
    def test_all_healthy_exits_zero(self, check, capsys):
        results = [_result("assets", "healthy"), _result("teams", "healthy")]
        assert check.report(results, check.FAILING_BANDS) == 0

    def test_an_error_band_fails(self, check, capsys):
        results = [_result("assets", "healthy"), _result("search", "error")]
        assert check.report(results, check.FAILING_BANDS) == 1

    def test_unknown_does_not_fail_by_default(self, check, capsys):
        """A domain that declared no checks has told us nothing, which is not a fault."""
        assert check.report([_result("media", "unknown")], check.FAILING_BANDS) == 0

    def test_degraded_does_not_fail_by_default(self, check, capsys):
        """A degraded dependency is worth an alarm, not a blocked deploy."""
        assert check.report([_result("audit", "degraded")], check.FAILING_BANDS) == 0

    @pytest.mark.parametrize("band", ["error", "degraded", "unknown"])
    def test_strict_fails_on_anything_short_of_healthy(self, check, capsys, band):
        assert check.report([_result("d", band)], check.STRICT_FAILING_BANDS) == 1

    def test_strict_still_passes_a_healthy_platform(self, check, capsys):
        assert check.report([_result("d", "healthy")], check.STRICT_FAILING_BANDS) == 0

    def test_the_failure_message_names_the_domains(self, check, capsys):
        check.report([_result("search", "error"), _result("audit", "error")], check.FAILING_BANDS)
        err = capsys.readouterr().err
        assert "search" in err and "audit" in err


class TestOutputOrder:
    def test_worst_bands_are_printed_first(self, check, capsys):
        results = [
            _result("a", "healthy"),
            _result("b", "unknown"),
            _result("c", "error"),
            _result("d", "degraded"),
        ]
        check.report(results, check.FAILING_BANDS)
        lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
        assert [line.split()[0] for line in lines[:4]] == [
            "error",
            "degraded",
            "unknown",
            "healthy",
        ]


class TestCheckFaultsAreNotDomainFaults:
    """A broken check must not accuse a working domain."""

    def test_an_unreachable_api_reports_unknown_not_error(self, check, monkeypatch):
        monkeypatch.setattr(check, "signed_post", lambda *_a, **_k: (0, {"error": "timed out"}))
        result = check.check_domain(object(), "https://api", "us-east-1", "assets", "t-1")
        assert result["band"] == "unknown"
        assert "unreachable" in result["reason"]

    @pytest.mark.parametrize("status", [403, 404, 500, 502])
    def test_an_http_failure_from_the_selftest_reports_unknown(self, check, monkeypatch, status):
        monkeypatch.setattr(check, "signed_post", lambda *_a, **_k: (status, {}))
        result = check.check_domain(object(), "https://api", "us-east-1", "assets", "t-1")
        assert result["band"] == "unknown"
        assert str(status) in result["reason"]

    def test_a_malformed_body_reports_unknown(self, check, monkeypatch):
        monkeypatch.setattr(check, "signed_post", lambda *_a, **_k: (200, {"data": "not-a-dict"}))
        assert (
            check.check_domain(object(), "https://api", "us", "assets", "t-1")["band"] == "unknown"
        )

    def test_a_real_error_band_is_passed_through(self, check, monkeypatch):
        monkeypatch.setattr(
            check,
            "signed_post",
            lambda *_a, **_k: (
                200,
                {
                    "data": {
                        "band": "error",
                        "latencyMs": 12,
                        "checks": [{"id": "t", "band": "error"}],
                    }
                },
            ),
        )
        result = check.check_domain(object(), "https://api", "us", "assets", "t-1")
        assert result["band"] == "error"
        assert result["latencyMs"] == 12
        assert result["checks"] == [{"id": "t", "band": "error"}]

    def test_a_missing_band_defaults_to_unknown_never_healthy(self, check, monkeypatch):
        monkeypatch.setattr(check, "signed_post", lambda *_a, **_k: (200, {"data": {}}))
        assert (
            check.check_domain(object(), "https://api", "us", "assets", "t-1")["band"] == "unknown"
        )


class TestDomainList:
    def test_it_comes_from_the_layer_list_and_excludes_the_observability_api(self, check):
        from constants import LambdaLayers, PlatformObservability

        domains = check._default_domains()
        expected = {name.removeprefix("domain-") for name in LambdaLayers.DOMAIN_LAYER_NAMES} - set(
            PlatformObservability.SELFTEST_EXCLUDED_DOMAINS
        )
        assert set(domains) == expected
        # The API that serves the self-test cannot meaningfully self-test itself.
        assert "platform_ops" not in domains

    def test_it_matches_the_domains_that_have_a_health_route(self, check):
        """Drift here is the failure mode: a domain with a route nobody smoke-checks,
        or a smoke check for a domain that has no route to answer it."""
        backend_src = _SCRIPT.parents[1] / "backend" / "src"
        with_routes = {
            path.parents[1].name
            for path in backend_src.glob("*/api/handler.py")
            if "register_health_route" in path.read_text()
        }
        assert set(check._default_domains()) == with_routes


class TestApiUrlResolution:
    """The check is worthless if it cannot find the deployment.

    The first version of ``resolve_api_url`` tried three invented SSM paths, none of
    which any stack writes. It therefore stopped before probing a single domain on every
    real deployment — a fact no test caught, because every test until now supplied the
    URL directly. These assert the resolution itself, against the constant the
    infrastructure actually publishes under.
    """

    def test_the_ssm_path_matches_the_one_the_api_stack_writes(self, check):
        from constants import SSMPaths

        assert check.API_ENDPOINT_SSM_PATH.format(
            resource_prefix="ml2", environment="dev"
        ) == SSMPaths.api_gateway_rest_api_endpoint("ml2", "dev")

    def test_the_fallback_id_path_matches_too(self, check):
        from constants import SSMPaths

        assert check.API_ID_SSM_PATH.format(
            resource_prefix="ml2", environment="dev"
        ) == SSMPaths.api_gateway_rest_api_id("ml2", "dev")

    def test_it_returns_the_endpoint_parameter_without_a_trailing_slash(self, check):
        """The endpoint parameter is written with one and every caller appends a path,
        so leaving it would produce a double slash in the request URL."""
        session = _FakeSession(
            {
                "/ml2/dev/api-gateway/rest-api-endpoint": "https://abc.execute-api.us-east-1.amazonaws.com/v1/"
            }
        )
        url = check.resolve_api_url(session, "ml2", "dev", "us-east-1")
        assert url == "https://abc.execute-api.us-east-1.amazonaws.com/v1"

    def test_it_falls_back_to_building_the_url_from_the_api_id(self, check):
        session = _FakeSession({"/ml2/dev/api-gateway/rest-api-id": "abc123"})
        url = check.resolve_api_url(session, "ml2", "dev", "us-east-1")
        assert url == "https://abc123.execute-api.us-east-1.amazonaws.com/v1"

    def test_it_returns_none_when_nothing_is_deployed(self, check):
        assert check.resolve_api_url(_FakeSession({}), "ml2", "dev", "us-east-1") is None


class _FakeSSM:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get_parameter(self, Name: str) -> dict:  # noqa: N803 - boto3's own kwarg name
        if Name not in self._values:
            raise KeyError(Name)
        return {"Parameter": {"Value": self._values[Name]}}


class _FakeSession:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def client(self, name: str, region_name: str | None = None) -> _FakeSSM:  # noqa: ARG002
        assert name == "ssm"
        return _FakeSSM(self._values)


class TestServiceTenantHeader:
    """Every service-to-service call must carry a non-reserved X-Tenant-ID, or the
    authorizer's IAM strategy fails the request closed before it reaches a domain."""

    def test_the_default_tenant_id_is_not_reserved(self, check):
        assert check.DEFAULT_TENANT_ID not in {"system", "platform"}
        assert check.DEFAULT_TENANT_ID.strip() == check.DEFAULT_TENANT_ID
        assert check.DEFAULT_TENANT_ID

    def test_signed_post_sends_the_tenant_header(self, check, monkeypatch):
        captured: dict = {}

        class _Request:
            def __init__(self, method, url, data=None):
                self.headers = {}

        class _Credentials:
            def get_frozen_credentials(self):
                return object()

        class _Session:
            def get_credentials(self):
                return _Credentials()

        def fake_sigv4(*_a, **_k):
            class _Signer:
                def add_auth(self, request):
                    captured["headers"] = dict(request.headers)

            return _Signer()

        monkeypatch.setattr(check, "AWSRequest", _Request)
        monkeypatch.setattr(check, "SigV4Auth", fake_sigv4)

        class _Proof:
            IDENTITY_PROOF_HEADER = "X-ML-Identity-Proof"

            @staticmethod
            def audience_for_url(_url):
                return "api"

            @staticmethod
            def mint_identity_proof(*_a, **_k):
                return "proof"

        monkeypatch.setattr(check, "_identity_proof_module", lambda: _Proof)

        class _CallerProof:
            @staticmethod
            def add_caller_proof(request, _credentials):
                request.headers["X-ML-Caller-Proof"] = "caller-proof"

        monkeypatch.setattr(check, "_caller_proof_module", lambda: _CallerProof)

        class _Response:
            status = 200

            def read(self):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(check.urllib.request, "urlopen", lambda *_a, **_k: _Response())

        check.signed_post(_Session(), "https://api/x", "us-east-1", "tenant-abc")
        assert captured["headers"]["X-Tenant-ID"] == "tenant-abc"
        assert captured["headers"]["X-ML-Identity-Proof"] == "proof"
        assert captured["headers"]["X-ML-Caller-Proof"] == "caller-proof"

    def test_the_check_role_tenant_is_the_default_tenant(self, check):
        from stacks.platform_console_service_stack import POST_DEPLOY_CHECK_TENANT_ID

        assert POST_DEPLOY_CHECK_TENANT_ID == check.DEFAULT_TENANT_ID

    def test_the_real_caller_proof_module_loads_by_path(self, check):
        assert check._caller_proof_module().PROOF_HEADER == "X-ML-Caller-Proof"


class TestConfiguredRegion:
    """The check must look where the environment is deployed, not in the shell's region."""

    _CONFIG = """\
resource_prefix: ml2
environments:
  # Development environment
  dev:
    aws_region: us-east-1   # deploy region
    cognito:
      aws_region: ignored-nested
  stage:
    aws_region: "eu-west-1"
  bare:
    account_id: "123456789012"
other:
  aws_region: not-an-environment
"""

    def _config(self, tmp_path):
        path = tmp_path / "deploy-config.yaml"
        path.write_text(self._CONFIG)
        return path

    def test_reads_the_environment_region(self, check, tmp_path):
        assert check._configured_region("dev", self._config(tmp_path)) == "us-east-1"
        assert check._configured_region("stage", self._config(tmp_path)) == "eu-west-1"

    def test_environment_without_a_region_falls_through(self, check, tmp_path):
        assert check._configured_region("bare", self._config(tmp_path)) is None

    def test_unknown_environment_or_missing_file(self, check, tmp_path):
        assert check._configured_region("prod", self._config(tmp_path)) is None
        assert check._configured_region("dev", tmp_path / "missing.yaml") is None
