"""The driver SDK's own behaviour: the runner's report and the hang guard."""

from __future__ import annotations

import pytest

from models.runtime.drivers.base import DeleteResult, DeploymentRecord

from ..driver_conformance.broken_fakes import BROKEN
from ..driver_conformance.fake_local_harness import FakeLocalHarness
from ..fake_local_driver import FakeLocalDriver
from . import CHECKS, MAX_WAIT_SECONDS, FakeCloudBase, SimulatedHang, run_conformance
from .checks import check_stalled_delete_is_bounded
from .harness import ConformanceFailure


def test_the_runner_reports_every_check_for_a_conforming_driver() -> None:
    report = run_conformance(FakeLocalHarness())
    assert report.passed, report.markdown()
    assert [r.name for r in report.results] == list(CHECKS)
    table = report.markdown()
    assert f"{len(CHECKS)}/{len(CHECKS)} checks pass" in table
    assert all(f"| `{name}` | pass |" in table for name in CHECKS)


def test_the_runner_keeps_going_and_names_each_failure() -> None:
    report = run_conformance(FakeLocalHarness(BROKEN["probe_classification"]))
    assert not report.passed
    assert "probe_classification" in {r.name for r in report.failed}
    assert len(report.results) == len(CHECKS)  # it did not stop at the first failure
    assert "FAIL: " in report.markdown()


def test_the_fake_clock_stops_a_driver_that_never_stops_waiting() -> None:
    cloud = FakeCloudBase()
    cloud.sleep(MAX_WAIT_SECONDS)
    with pytest.raises(SimulatedHang):
        cloud.sleep(1)


class _WaitsForever(FakeLocalDriver):
    """Polls until the resource is gone, with no bound."""

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        name = deployment.physical_names["endpoint"]
        self.cloud.delete(name)
        while self.cloud.exists(name):
            self.cloud.sleep(60)
        return DeleteResult(deleted=[name], remaining_registry_rows=[])


def test_a_driver_that_waits_forever_fails_the_stalled_delete_check() -> None:
    with pytest.raises(ConformanceFailure, match="never stopped waiting"):
        check_stalled_delete_is_bounded(FakeLocalHarness(_WaitsForever))
