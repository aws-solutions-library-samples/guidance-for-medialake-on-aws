"""Tests for the domain self-test endpoint helper.

The endpoint being replaced returned a hardcoded ``{"dynamodb": "ok"}`` without
touching DynamoDB. These tests pin the three rules that stop that recurring:

* a check is only reported if it actually ran,
* a timed-out check is ``unknown`` and never ``healthy``,
* no registered checks means ``unknown``, not a free pass to green.
"""

from __future__ import annotations

import threading
import time

import pytest
from shared_utilities.health import HealthBand
from shared_utilities.health_route import (
    DEFAULT_CHECK_TIMEOUT_SECONDS,
    DependencyCheck,
    build_health_payload,
    dynamo_table_check,
    event_bus_check,
    opensearch_cluster_check,
    run_checks,
    s3_bucket_check,
    ssm_parameter_check,
)


def ok_check(check_id: str = "ok") -> DependencyCheck:
    return DependencyCheck(id=check_id, probe=lambda: None)


def failing_check(check_id: str = "bad", *, critical: bool = True) -> DependencyCheck:
    def probe() -> None:
        raise ConnectionError("could not connect")

    return DependencyCheck(id=check_id, probe=probe, critical=critical)


def slow_check(check_id: str = "slow", *, timeout: float = 0.05) -> DependencyCheck:
    def probe() -> None:
        time.sleep(timeout * 20)

    return DependencyCheck(id=check_id, probe=probe, timeout_seconds=timeout)


# ---------------------------------------------------------------------------
# run_checks
# ---------------------------------------------------------------------------


class TestRunChecks:
    def test_a_passing_probe_is_healthy(self):
        results = run_checks([ok_check()])
        assert results[0].band is HealthBand.HEALTHY
        assert results[0].error is None

    def test_latency_is_always_recorded(self):
        results = run_checks([ok_check()])
        assert results[0].latency_ms is not None
        assert results[0].latency_ms >= 0

    def test_a_failing_critical_probe_is_error(self):
        results = run_checks([failing_check()])
        assert results[0].band is HealthBand.ERROR

    def test_a_failing_non_critical_probe_is_degraded(self):
        """A dependency a domain can serve reads without should not read as down."""
        results = run_checks([failing_check(critical=False)])
        assert results[0].band is HealthBand.DEGRADED

    def test_failure_reports_the_exception_type(self):
        results = run_checks([failing_check()])
        assert results[0].error is not None
        assert "ConnectionError" in results[0].error

    def test_a_timeout_is_unknown_never_healthy(self):
        """Absence of evidence is not evidence of health."""
        results = run_checks([slow_check()])
        assert results[0].band is HealthBand.UNKNOWN

    def test_a_timeout_reports_the_budget_it_exceeded(self):
        results = run_checks([slow_check(timeout=0.05)])
        assert results[0].error is not None
        assert "timed out after 50ms" in results[0].error

    def test_a_timeout_still_records_latency(self):
        """A 3s timeout and an 8ms refusal are different problems."""
        results = run_checks([slow_check(timeout=0.05)])
        assert results[0].latency_ms is not None
        assert results[0].latency_ms >= 40

    def test_a_hung_probe_does_not_hold_the_check_past_its_budget(self):
        """The budget is an upper bound, not a label.

        A probe blocked on a dead network path (the failure this endpoint exists
        to catch) must not keep the check waiting until botocore's own retries
        give up. Leaving a ``with ThreadPoolExecutor()`` block waits for the
        worker, so the check used to return only after the probe finished.
        """
        release = threading.Event()

        def hung_probe() -> None:
            release.wait(5)

        check = DependencyCheck(id="hung", probe=hung_probe, timeout_seconds=0.05)
        started = time.perf_counter()
        try:
            results = run_checks([check])
        finally:
            release.set()
        elapsed = time.perf_counter() - started

        assert results[0].band is HealthBand.UNKNOWN
        assert elapsed < 1.0, f"check waited {elapsed:.2f}s for a 50ms budget"

    def test_one_broken_probe_does_not_hide_the_others(self):
        results = run_checks([ok_check("a"), failing_check("b"), ok_check("c")])
        assert [check.id for check in results] == ["a", "b", "c"]
        assert [check.band for check in results] == [
            HealthBand.HEALTHY,
            HealthBand.ERROR,
            HealthBand.HEALTHY,
        ]

    def test_no_checks_yields_no_results(self):
        assert run_checks([]) == []

    def test_default_timeout_is_short_enough_to_be_usable_in_an_incident(self):
        assert 0 < DEFAULT_CHECK_TIMEOUT_SECONDS <= 5


# ---------------------------------------------------------------------------
# build_health_payload
# ---------------------------------------------------------------------------


class TestBuildHealthPayload:
    def test_band_is_the_worst_check(self):
        results = run_checks([ok_check("a"), failing_check("b")])
        payload = build_health_payload("reviews", results, cold_start=False)
        assert payload["band"] == "error"

    def test_a_timeout_does_not_outrank_a_measured_warning(self):
        """unknown ranks below degraded, so a real warning still surfaces."""
        results = run_checks([slow_check("s"), failing_check("d", critical=False)])
        payload = build_health_payload("reviews", results, cold_start=False)
        assert payload["band"] == "degraded"

    def test_all_healthy_is_healthy(self):
        payload = build_health_payload("reviews", run_checks([ok_check()]), cold_start=False)
        assert payload["band"] == "healthy"

    def test_no_checks_is_unknown_not_healthy(self):
        """Declaring no dependencies proves only that the code loaded."""
        payload = build_health_payload("reviews", [], cold_start=False)
        assert payload["band"] == "unknown"
        assert payload["checks"] == []

    def test_reports_only_checks_that_ran(self):
        """The endpoint this replaces asserted 'dynamodb: ok' without touching it."""
        payload = build_health_payload(
            "reviews", run_checks([ok_check("only-one")]), cold_start=False
        )
        assert [check["id"] for check in payload["checks"]] == ["only-one"]

    def test_carries_the_domain(self):
        payload = build_health_payload("reviews", [], cold_start=False)
        assert payload["domain"] == "reviews"

    def test_cold_start_is_reported(self):
        """Import-time failures only surface on a cold start, so the flag matters."""
        assert build_health_payload("d", [], cold_start=True)["coldStart"] is True
        assert build_health_payload("d", [], cold_start=False)["coldStart"] is False

    def test_build_version_included_when_known(self):
        payload = build_health_payload("d", [], cold_start=False, build_version="a3f19c2")
        assert payload["buildVersion"] == "a3f19c2"

    def test_build_version_omitted_when_unknown(self):
        assert "buildVersion" not in build_health_payload("d", [], cold_start=False)

    def test_extra_fields_merge(self):
        payload = build_health_payload("d", [], cold_start=False, extra={"layerVersions": [37]})
        assert payload["layerVersions"] == [37]

    def test_payload_keys_are_camel_case(self):
        """Emitted with convert_case=False, so the keys must already be camelCase."""
        payload = build_health_payload("d", run_checks([ok_check()]), cold_start=True)
        for key in payload:
            assert "_" not in key, key
        for check in payload["checks"]:
            for key in check:
                assert "_" not in key, key


# ---------------------------------------------------------------------------
# Probe factories
# ---------------------------------------------------------------------------


class TestProbeFactories:
    @pytest.mark.parametrize(
        ("factory", "kwargs", "env_var"),
        [
            (dynamo_table_check, {"table_env": "MISSING_TABLE_ENV"}, "MISSING_TABLE_ENV"),
            (event_bus_check, {"bus_env": "MISSING_BUS_ENV"}, "MISSING_BUS_ENV"),
            (s3_bucket_check, {"bucket_env": "MISSING_BUCKET_ENV"}, "MISSING_BUCKET_ENV"),
            (
                ssm_parameter_check,
                {"parameter_env": "MISSING_PARAM_ENV"},
                "MISSING_PARAM_ENV",
            ),
            (
                opensearch_cluster_check,
                {"endpoint_env": "MISSING_OS_ENDPOINT_ENV"},
                "MISSING_OS_ENDPOINT_ENV",
            ),
        ],
    )
    def test_missing_env_var_fails_the_check_rather_than_skipping_it(
        self, factory, kwargs, env_var, monkeypatch
    ):
        """A domain that lost its table name is misconfigured, not healthy."""
        monkeypatch.delenv(env_var, raising=False)
        check = factory("probe", **kwargs)
        results = run_checks([check])
        assert results[0].band is HealthBand.ERROR
        assert results[0].error is not None
        assert env_var in results[0].error

    def test_factories_produce_dependency_checks_with_the_given_id(self):
        check = dynamo_table_check("reviews-table", table_env="REVIEWS_TABLE")
        assert isinstance(check, DependencyCheck)
        assert check.id == "reviews-table"
        assert check.critical is True

    def test_criticality_is_configurable(self):
        check = s3_bucket_check("bucket", bucket_env="B", critical=False)
        assert check.critical is False

    def test_event_bus_check_defaults_its_id_and_env(self):
        check = event_bus_check()
        assert check.id == "event-bus"

    def test_timeout_is_configurable(self):
        check = dynamo_table_check("t", table_env="T", timeout_seconds=0.5)
        assert check.timeout_seconds == 0.5

    def test_checks_are_immutable(self):
        check = ok_check()
        with pytest.raises(AttributeError):
            check.id = "renamed"  # type: ignore[misc]

    def test_opensearch_check_defaults_its_id(self):
        assert opensearch_cluster_check().id == "opensearch"


class TestOpenSearchClusterCheck:
    """The colour-to-band decision, exercised without a cluster.

    ``red`` must reach the ``error`` band. The platform console maps ``red`` to
    ``degraded``; that under-reports a cluster whose primary shards are unassigned,
    so this probe is deliberately stricter than that surface.
    """

    @staticmethod
    def _check_with_response(monkeypatch, body: dict | None, *, status_code: int = 200):
        import json as _json
        import urllib.request

        class _Response:
            def read(self):
                return b"" if body is None else _json.dumps(body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
        monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
        monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: _Response())

        class _Frozen:
            access_key = "AK"
            secret_key = "SK"
            token = None

        class _Credentials:
            def get_frozen_credentials(self):
                return _Frozen()

        class _Creds:
            def get_credentials(self):
                return _Credentials()

        from botocore import auth as _auth
        from botocore import session as _session

        monkeypatch.setattr(_session, "Session", lambda *_a, **_k: _Creds())
        monkeypatch.setattr(_auth.SigV4Auth, "add_auth", lambda self, request: None)
        return run_checks([opensearch_cluster_check(timeout_seconds=1.0)])[0]

    def test_green_is_healthy(self, monkeypatch):
        assert self._check_with_response(monkeypatch, {"status": "green"}).band is (
            HealthBand.HEALTHY
        )

    def test_yellow_passes_because_every_read_still_succeeds(self, monkeypatch):
        assert self._check_with_response(monkeypatch, {"status": "yellow"}).band is (
            HealthBand.HEALTHY
        )

    def test_red_is_an_error_not_merely_degraded(self, monkeypatch):
        result = self._check_with_response(monkeypatch, {"status": "red"})
        assert result.band is HealthBand.ERROR
        assert result.error is not None
        assert "red" in result.error

    def test_a_response_with_no_status_is_not_reported_healthy(self, monkeypatch):
        result = self._check_with_response(monkeypatch, {})
        assert result.band is HealthBand.ERROR
        assert result.error is not None
        assert "no status" in result.error


class TestOpenSearchIndexCheck:
    """The probe a domain should use, and why the cluster one was wrong for them.

    Under FGAC a domain's role holds index-level permissions and no
    ``cluster:monitor/health``, so ``opensearch_cluster_check`` returned 403 from every
    domain that used it — audit, reviews and search all reported ``error`` against a
    healthy cluster on a live deployment. That is not evidence about the domain; it is
    the probe asking for authority the service was never meant to have.

    These tests pin the URL the probe requests, because the URL *is* the fix: the path
    determines which FGAC permission is exercised, and ``_search?size=0`` is the same
    one the domain's real query path uses.
    """

    @staticmethod
    def _run(monkeypatch, *, body: dict | None, index: str | None = "assets-0001", **kwargs):
        import json as _json
        import urllib.request

        from shared_utilities.health_route import opensearch_index_check

        requested: dict[str, str] = {}

        class _Response:
            def read(self):
                return b"" if body is None else _json.dumps(body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _urlopen(request, *_a, **_k):
            requested["url"] = getattr(request, "full_url", str(request))
            return _Response()

        monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
        monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
        if index is None:
            monkeypatch.delenv("SEARCH_INDEX_NAME", raising=False)
        else:
            monkeypatch.setenv("SEARCH_INDEX_NAME", index)
        monkeypatch.setattr(urllib.request, "urlopen", _urlopen)

        class _Frozen:
            access_key = "AK"
            secret_key = "SK"
            token = None

        class _Credentials:
            def get_frozen_credentials(self):
                return _Frozen()

        class _Creds:
            def get_credentials(self):
                return _Credentials()

        from botocore import auth as _auth
        from botocore import session as _session

        monkeypatch.setattr(_session, "Session", lambda *_a, **_k: _Creds())
        monkeypatch.setattr(_auth.SigV4Auth, "add_auth", lambda self, request: None)

        check = opensearch_index_check(index_env="SEARCH_INDEX_NAME", timeout_seconds=1.0, **kwargs)
        return run_checks([check])[0], requested

    def test_a_search_response_is_healthy(self, monkeypatch):
        result, _ = self._run(monkeypatch, body={"hits": {"total": {"value": 0}}})
        assert result.band is HealthBand.HEALTHY

    def test_it_probes_the_domains_own_index_not_the_cluster(self, monkeypatch):
        """The whole point. ``_cluster/health`` is what returned 403."""
        _, requested = self._run(monkeypatch, body={"hits": {}})
        assert requested["url"].endswith("/assets-0001/_search?size=0")
        assert "_cluster" not in requested["url"]

    def test_it_reads_no_documents(self, monkeypatch):
        """``size=0`` returns counts only, so no tenant data is touched by a probe that
        anyone with observability read access can trigger."""
        _, requested = self._run(monkeypatch, body={"hits": {}})
        assert "size=0" in requested["url"]

    def test_a_missing_index_name_fails_rather_than_skipping(self, monkeypatch):
        """A domain that does not know its index name is misconfigured, and reporting
        healthy is how that reaches production."""
        result, _ = self._run(monkeypatch, body={"hits": {}}, index=None)
        assert result.band is HealthBand.ERROR
        assert result.error is not None
        assert "SEARCH_INDEX_NAME" in result.error

    def test_a_default_index_covers_a_caller_that_defaults_in_code(self, monkeypatch):
        """audit defaults its read alias in ``search_gateway``; the probe must be able
        to match that rather than disagreeing with the query path."""
        result, requested = self._run(
            monkeypatch, body={"hits": {}}, index=None, default_index="activity-events-read"
        )
        assert result.band is HealthBand.HEALTHY
        assert requested["url"].endswith("/activity-events-read/_search?size=0")

    def test_a_response_with_no_hits_section_is_not_healthy(self, monkeypatch):
        result, _ = self._run(monkeypatch, body={})
        assert result.band is HealthBand.ERROR
        assert result.error is not None
        assert "hits" in result.error

    def test_a_refusal_lands_in_the_error_band(self, monkeypatch):
        """The 403 case, which is what a wrong-permission probe produced. It must be
        visible as an error with the cause attached, not swallowed."""
        import urllib.error
        import urllib.request

        from shared_utilities.health_route import opensearch_index_check

        monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
        monkeypatch.setenv("SEARCH_INDEX_NAME", "assets-0001")

        def _forbidden(*_a, **_k):
            raise urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)

        monkeypatch.setattr(urllib.request, "urlopen", _forbidden)

        class _Frozen:
            access_key = "AK"
            secret_key = "SK"
            token = None

        class _Credentials:
            def get_frozen_credentials(self):
                return _Frozen()

        from botocore import auth as _auth
        from botocore import session as _session

        monkeypatch.setattr(
            _session,
            "Session",
            lambda *_a, **_k: type("S", (), {"get_credentials": lambda s: _Credentials()})(),
        )
        monkeypatch.setattr(_auth.SigV4Auth, "add_auth", lambda self, request: None)

        result = run_checks(
            [opensearch_index_check(index_env="SEARCH_INDEX_NAME", timeout_seconds=1.0)]
        )[0]
        assert result.band is HealthBand.ERROR
        assert result.error is not None
        assert "403" in result.error


class TestTheDomainsUseTheIndexCheck:
    """Pins the choice at the call sites, since that is where it was wrong.

    The helper being available is not the fix; the three domains switching to it is.
    A domain reverting to the cluster check would 403 again, and only on a real
    deployment.
    """

    @staticmethod
    def _handler_source(domain: str) -> str:
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        return (root / "backend" / "src" / domain / "api" / "handler.py").read_text()

    @pytest.mark.parametrize("domain", ["audit", "reviews", "search"])
    def test_the_domain_registers_the_index_check(self, domain):
        source = self._handler_source(domain)
        assert "opensearch_index_check(" in source, domain

    @pytest.mark.parametrize("domain", ["audit", "reviews", "search"])
    def test_no_domain_registers_the_cluster_check(self, domain):
        """The cluster check is for the platform console, which holds cluster
        permissions. A domain calling it is the bug."""
        assert "opensearch_cluster_check" not in self._handler_source(domain), domain
