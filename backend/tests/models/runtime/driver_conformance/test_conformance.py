"""Run the driver conformance suite.

* Every installable registered driver (``experimental`` or ``accepted``, in the
  production and the test registry) runs every check through its harness, or is skipped
  with a reasoned pending entry. ``fake-local`` (over ``FakeCloud``), ``sagemaker-async``
  (over ``SageMakerFakeCloud``, task 1.3) and ``lambda-container`` (over
  ``LambdaFakeCloud``, task 4.3) run every check; nothing is pending.
* Each check fails against the deliberately broken fake built to violate it.
"""

from __future__ import annotations

import pytest

from models.runtime.driver_registry import load_registry

from ..driver_sdk import CHECKS, ConformanceFailure, ConformanceHarness
from ..paths import REAL_REGISTRY, TEST_REGISTRY
from .broken_fakes import BROKEN
from .fake_local_harness import FakeLocalHarness
from .lambda_container_harness import LambdaContainerHarness
from .sagemaker_async_harness import SageMakerAsyncHarness

INSTALLABLE = ("experimental", "accepted")

#: driver ID → its conformance harness.
HARNESSES: dict[str, type[ConformanceHarness]] = {
    "fake-local": FakeLocalHarness,
    "sagemaker-async": SageMakerAsyncHarness,
    "lambda-container": LambdaContainerHarness,
}

#: driver ID → why it has no harness yet. A ceiling: an entry that gains a harness, or
#: names a driver that is no longer installable, fails ``test_harness_coverage``.
PENDING: dict[str, str] = {}

#: The conformance list, in the design's order.
SECTION_19_5 = [
    "plan_determinism",
    "idempotent_provision",
    "crash_resume",
    "registry_before_create",
    "descriptor_shape",
    "upgrade_failure_keeps_previous",
    "drain_respects_ttl",
    "delete_leaves_no_registry_row",
    "partial_delete_keeps_deploykey",
    "probe_classification",
    "invocation_outcomes",
    "quota_refusal",
    "capability_refusal",
    "image_contract_refusal",
    # Failure injection.
    "capacity_failure_recovers",
    "stalled_delete_is_bounded",
]


def _installable_driver_ids() -> list[str]:
    ids = {
        entry.id
        for path in (REAL_REGISTRY, TEST_REGISTRY)
        for entry in load_registry(path).entries
        if entry.acceptance in INSTALLABLE
    }
    return sorted(ids)


SUBJECTS = _installable_driver_ids()


@pytest.mark.parametrize("check", list(CHECKS))
@pytest.mark.parametrize("driver_id", SUBJECTS)
def test_registered_driver_conforms(driver_id: str, check: str) -> None:
    if driver_id in PENDING:
        pytest.skip(PENDING[driver_id])
    CHECKS[check](HARNESSES[driver_id]())


@pytest.mark.parametrize("check", list(CHECKS))
def test_the_broken_fake_fails_the_check(check: str) -> None:
    harness = FakeLocalHarness(driver_cls=BROKEN[check])
    with pytest.raises(ConformanceFailure):
        CHECKS[check](harness)


def test_the_suite_is_section_19_5() -> None:
    assert list(CHECKS) == SECTION_19_5


def test_every_check_has_a_broken_fake() -> None:
    assert set(BROKEN) == set(CHECKS)


def test_harness_coverage() -> None:
    """Every installable driver has exactly one of a harness or a pending reason."""
    assert {"fake-local", "sagemaker-async", "lambda-container"} <= set(SUBJECTS)
    for driver_id in SUBJECTS:
        assert (driver_id in HARNESSES) != (driver_id in PENDING), driver_id
    assert set(HARNESSES) | set(PENDING) <= set(SUBJECTS), "stale harness or pending entry"
    assert all(reason.strip() and "1.3" in reason for reason in PENDING.values())


def test_the_harness_runs_the_registry_control_adapter() -> None:
    """The suite tests what the registry dispatches to, not a hand-picked class."""
    from models.runtime.drivers.registry_dispatch import import_control_adapter

    for harness in (FakeLocalHarness(), SageMakerAsyncHarness(), LambdaContainerHarness()):
        assert harness.driver_cls is import_control_adapter(harness.entry)
