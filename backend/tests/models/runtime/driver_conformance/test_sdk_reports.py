"""Both initial drivers through the driver SDK runner.

``run_conformance`` over each production driver's harness must pass every check. With
``DRIVER_SDK_REPORT_DIR`` set, the report each acceptance record cites is written there as
``<driver>.md``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ..driver_sdk import CHECKS, run_conformance
from ..paths import REAL_REGISTRY
from .lambda_container_harness import LambdaContainerHarness
from .sagemaker_async_harness import SageMakerAsyncHarness


@pytest.mark.parametrize("harness_cls", [SageMakerAsyncHarness, LambdaContainerHarness])
def test_the_accepted_driver_passes_the_sdk(harness_cls) -> None:  # noqa: ANN001
    report = run_conformance(harness_cls())
    out = os.environ.get("DRIVER_SDK_REPORT_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / f"{report.driver_id}.md").write_text(report.markdown() + "\n")
    assert report.passed, report.markdown()
    assert len(report.results) == len(CHECKS)


@pytest.mark.parametrize("harness_cls", [SageMakerAsyncHarness, LambdaContainerHarness])
def test_the_acceptance_record_cites_the_current_report(harness_cls) -> None:  # noqa: ANN001
    """``<driver>/sdk-conformance.md`` holds today's table, and ``acceptance.md`` links it."""
    report = run_conformance(harness_cls())
    folder = REAL_REGISTRY.parent / report.driver_id
    committed = (folder / "sdk-conformance.md").read_text()
    assert report.markdown() in committed, "regenerate sdk-conformance.md (see its header)"
    assert "(sdk-conformance.md)" in (folder / "acceptance.md").read_text()
