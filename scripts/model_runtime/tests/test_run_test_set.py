"""The test-set runner and evidence writer (task 5.1a), against a fake API."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("run_test_set", HERE / "run_test_set.py")
assert _spec is not None and _spec.loader is not None
rts = importlib.util.module_from_spec(_spec)
sys.modules["run_test_set"] = rts
_spec.loader.exec_module(rts)

REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend" / "src"))


class FakeApi:
    def __init__(self, durations, *, fail=(), unpriced=()) -> None:
        self.durations, self.fail, self.unpriced = (
            list(durations),
            set(fail),
            set(unpriced),
        )
        self.started: list[dict] = []
        self.polls: dict[str, int] = {}

    def start(self, pipeline_id, payload):
        self.started.append({"pipeline": pipeline_id, **payload})
        return f"exec-{len(self.started)}"

    def execution(self, eid):
        self.polls[eid] = self.polls.get(eid, 0) + 1
        if self.polls[eid] < 2:
            return {"status": "RUNNING"}
        i = int(eid.split("-")[1]) - 1
        return {
            "status": "FAILED" if i in self.fail else "SUCCEEDED",
            "durationSeconds": self.durations[i],
        }

    def cost(self, eid):
        i = int(eid.split("-")[1]) - 1
        if i in self.unpriced:
            return {"totalCostUsd": 0.0, "unpricedServices": ["sagemaker"]}
        return {"totalCostUsd": 0.02}


def _run(api, ref="text-to-image@1"):
    _, items = rts.load_items(ref)
    return [rts.run_item(api, "p-1", it, {}, sleep=lambda _s: None) for it in items]


def test_a_full_run_writes_complete_evidence() -> None:
    api = FakeApi([400] + [10, 12, 9, 11, 30, 10, 10, 13, 12])
    runs = _run(api)
    ev = rts.build_evidence(
        runs,
        test_set="text-to-image@1",
        deployment="m2-dev",
        revision="7" * 40,
        profile="diffusers-async",
        instance="ml.g6e.xlarge",
        today="2026-11-12",
    )
    assert ev["metrics"] == {
        "cold_start_seconds": 400.0,
        "p50_seconds": 11.0,
        "p95_seconds": 30.0,
        "cost_per_item_usd": 0.02,
    }
    assert ev["errors"] == 0 and len(ev["executions"]) == 10
    assert (
        api.started[0]["prompt"]
        and api.started[0]["aspectRatio"] == "1:1"
        and api.started[0]["testItem"] == "person-portrait"
    )
    # never a sign-off: the reviewer fills those, and the schema refuses the placeholders
    assert ev["reviewer"].startswith("TODO") and ev["mr"].startswith("TODO")


def test_the_written_evidence_passes_g20_once_signed_off() -> None:
    from models.runtime import test_sets as ts  # noqa: PLC0415

    runs = _run(FakeApi([400] + [10] * 9))
    ev = rts.build_evidence(
        runs,
        test_set="text-to-image@1",
        deployment="m2-dev",
        revision="7" * 40,
        profile="diffusers-async",
        instance="ml.g6e.xlarge",
        today="2026-11-12",
    )
    with pytest.raises(ValueError, match="placeholder|valid date"):
        ts.TrustEvidence.model_validate(ev)
    signed = ts.TrustEvidence.model_validate(
        ev | {"reviewer": "medialake-maintainers", "signed_off_at": "2026-11-12", "mr": "!9"}
    )
    root = REPO_ROOT / ts.TEST_SETS_RELATIVE_PATH
    assert (
        ts.evidence_problems(
            signed,
            task="text-to-image",
            root=root,
            revision="7" * 40,
            profile="diffusers-async",
        )
        == []
    )


def test_a_failed_item_is_counted_as_an_error() -> None:
    runs = _run(FakeApi([400] + [10] * 9, fail={3}))
    ev = rts.build_evidence(
        runs,
        test_set="text-to-image@1",
        deployment="d",
        revision=None,
        profile=None,
        instance="x",
    )
    assert ev["errors"] == 1


def test_an_unpriced_execution_records_no_cost_rather_than_too_little() -> None:
    runs = _run(FakeApi([400] + [10] * 9, unpriced={2}))
    ev = rts.build_evidence(
        runs,
        test_set="text-to-image@1",
        deployment="d",
        revision=None,
        profile=None,
        instance="x",
    )
    assert "cost_per_item_usd" not in ev["metrics"]


def test_image_to_image_items_send_their_uploaded_asset() -> None:
    _, items = rts.load_items("image-to-image@1")
    amap = {i["input"]: f"asset-{n}" for n, i in enumerate(items)}
    api = FakeApi([100] + [10] * 4)
    for it in items:
        rts.run_item(api, "p", it, amap, sleep=lambda _s: None)
    assert [s["assetId"] for s in api.started] == [f"asset-{n}" for n in range(5)]
    with pytest.raises(SystemExit, match="no asset ID"):
        rts.payload_for(items[0], {})


@pytest.mark.parametrize(
    ("values", "q", "expected"),
    [([1, 2, 3, 4], 50, 2), ([1, 2, 3, 4], 95, 4), ([5], 95, 5)],
)
def test_percentiles_are_nearest_rank(values, q, expected) -> None:
    assert rts.percentile(values, q) == expected


class QueuedApi(FakeApi):
    """A start is queued: the execution record is missing ({}) for its first poll."""

    def execution(self, eid):
        if self.polls.get(eid, 0) == 0:
            self.polls[eid] = 1
            return {}
        return super().execution(eid)


def test_a_queued_start_not_recorded_yet_is_waited_for() -> None:
    api = QueuedApi([10] * 10)
    runs = _run(api)
    assert all(r.status == "SUCCEEDED" for r in runs)


def test_an_execution_that_is_never_recorded_fails(monkeypatch) -> None:
    class NeverApi(FakeApi):
        def execution(self, eid):
            return {}

    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(rts.time, "monotonic", lambda: next(clock))
    _, items = rts.load_items("text-to-image@1")
    with pytest.raises(SystemExit, match="never recorded"):
        rts.run_item(NeverApi([10]), "p-1", items[0], {}, sleep=lambda _s: None)


def test_an_unpriced_model_invocation_is_no_cost_not_a_free_one() -> None:
    class ModelUnpriced(FakeApi):
        def cost(self, eid):
            return {
                "totalCostUsd": 0.00001,
                "unpricedServices": [],
                "complete": False,
                "modelUnpricedCount": 1,
            }

    runs = _run(ModelUnpriced([10] * 10))
    assert all(r.cost_usd is None for r in runs)
