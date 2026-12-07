"""The home runtime-model teardown."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import teardown_runtime_models as t  # noqa: E402


def S(v: str) -> dict[str, str]:  # noqa: N802
    return {"S": v}


class FakeTable:
    """Models and locations whose status moves when the fake functions are invoked."""

    def __init__(self, models: dict[str, str], locations: dict[str, str]) -> None:
        self.models, self.locs = dict(models), dict(locations)
        self.deployments: dict[str, list[tuple[str, str, str]]] = {}

    def location_ids(self) -> list[str]:
        return sorted(self.locs)

    def installation_ids(self) -> list[str]:
        return sorted(self.models)

    def partition(self, iid: str) -> list[dict[str, Any]]:
        out = [{"SK": S("MODEL"), "aggregate_status": S(self.models[iid])}]
        for did, loc, status in self.deployments.get(iid, []):
            out.append(
                {
                    "SK": S(f"DEPLOYMENT#{did}"),
                    "deployment_id": S(did),
                    "location_id": S(loc),
                    "status": S(status),
                }
            )
        return out

    def location(self, loc: str) -> dict[str, Any] | None:
        return {"status": S(self.locs[loc])} if loc in self.locs else None


def _teardown(
    table: FakeTable, *, on_uninstall=None, on_decommission=None, dry_run=False
):  # noqa: ANN001, ANN202
    calls: list[tuple[str, dict[str, Any]]] = []

    def invoke(fn: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((fn, payload))
        if fn == "deploy" and on_uninstall:
            on_uninstall(payload["installationId"])
        if fn == "api" and on_decommission:
            on_decommission(payload["path"].rsplit("/", 1)[1])
        return {"statusCode": 202}

    clock = iter(range(0, 10_000, 30))
    td = t.Teardown(
        table=table,  # type: ignore[arg-type]
        invoke=invoke,
        functions={"deploy_model": "deploy", "api": "api"},
        dry_run=dry_run,
        timeout_s=120,
        sleep=lambda _s: None,
        clock=lambda: next(clock),
        log=lambda _m: None,
    )
    return td, calls


def test_a_clean_teardown_uninstalls_then_decommissions() -> None:
    table = FakeTable(
        {"m1": "ready", "m2": "removed"},
        {"loc-a": "enabled", "loc-b": "decommissioned"},
    )
    td, calls = _teardown(
        table,
        on_uninstall=lambda iid: table.models.__setitem__(iid, "removed"),
        on_decommission=lambda loc: table.locs.__setitem__(loc, "decommissioned"),
    )
    report = td.run()
    assert report.clean
    assert [(fn, p.get("installationId") or p.get("path")) for fn, p in calls] == [
        ("deploy", "m1"),
        ("api", "/models/runtime/locations/loc-a"),
    ]
    event = calls[1][1]
    assert event["httpMethod"] == "DELETE" and event["headers"][
        "Idempotency-Key"
    ].startswith("teardown-")


def test_an_unverified_cleanup_is_reported_and_locations_are_left() -> None:
    # loc-b was decommissioned before: it is not "left".
    table = FakeTable({"m1": "ready"}, {"loc-a": "enabled", "loc-b": "decommissioned"})
    table.deployments["m1"] = [("d1", "loc-a", "cleanup_pending")]
    td, calls = _teardown(
        table, on_uninstall=lambda iid: table.models.__setitem__(iid, "removing")
    )
    report = td.run()
    assert not report.clean
    assert report.models_left == ["m1: removing"]
    assert report.deployments_stuck == ["m1/d1 at loc-a: cleanup_pending"]
    assert report.locations_left == ["loc-a: not attempted"]
    assert [fn for fn, _ in calls] == ["deploy"]  # no decommission was attempted


def test_a_location_that_stays_cleanup_pending_fails_the_teardown() -> None:
    table = FakeTable({}, {"loc-a": "enabled"})
    td, _ = _teardown(
        table,
        on_decommission=lambda loc: table.locs.__setitem__(loc, "cleanup_pending"),
    )
    report = td.run()
    assert report.locations_left == ["loc-a: cleanup_pending"]


def test_dry_run_changes_nothing() -> None:
    table = FakeTable({"m1": "ready"}, {"loc-a": "enabled"})
    td, calls = _teardown(table, dry_run=True)
    report = td.run()
    assert calls == [] and not report.clean


def test_the_lambda_client_outwaits_the_deploy_worker_and_never_retries() -> None:
    """The worker's timeout is 300 s; a 60 s client read cut uninstalls off (2026-11-21)."""
    from teardown_runtime_models import LAMBDA_CLIENT_CONFIG

    assert LAMBDA_CLIENT_CONFIG["read_timeout"] > 300
    assert LAMBDA_CLIENT_CONFIG["retries"] == {"total_max_attempts": 1}
