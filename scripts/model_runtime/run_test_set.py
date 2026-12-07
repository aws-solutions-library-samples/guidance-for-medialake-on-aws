#!/usr/bin/env python3
"""Run a model test set through a Media Lake pipeline and write the ``trust_evidence`` block.

runtime-models-huggingface, task 5.1a. The output is the YAML block a catalog MR pastes
under the entry it marks ``tested``. Extlint gate G21 then checks it against the test set and
its thresholds. The reviewer and MR fields are left for the reviewer to fill: the sign-off is a
person's judgement, so this script never writes one.

How a run is measured:
* the first item runs alone, from a model that has scaled to zero; its execution time is
  ``cold_start_seconds``;
* the rest run one after another, warm; ``p50_seconds`` and ``p95_seconds`` are over them;
* ``cost_per_item_usd`` is the mean of each execution's ``totalCostUsd``
  (``GET /pipelines/executions/{id}/cost``); a run with any unpriced execution records no cost,
  and the evidence then fails G21 rather than understating it;
* ``errors`` counts executions that did not succeed.

Usage::

    MEDIALAKE_API_URL=https://…/v1 MEDIALAKE_TOKEN=… \\
      python3 scripts/model_runtime/run_test_set.py \\
        --test-set text-to-image@1 --pipeline <pipelineId> \\
        --deployment reference-dev --revision <sha> --profile diffusers-async \\
        --instance ml.g6e.xlarge [--asset-map assets.json] > evidence.yaml

``--asset-map`` maps each item ``input`` (``inputs/cube.png``) to the asset ID it was uploaded as,
for tasks whose items carry an input.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_SETS = REPO_ROOT / "extensions" / "models" / "test-sets"
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED", "CANCELLED"}
#: How long a queued start may take to appear as an execution record.
RECORD_GRACE_SECONDS = 300


@dataclass(frozen=True)
class Run:
    item_id: str
    execution_id: str
    status: str
    seconds: float | None
    cost_usd: float | None


class Client(Protocol):
    def start(self, pipeline_id: str, payload: Mapping[str, Any]) -> str: ...
    def execution(self, execution_id: str) -> Mapping[str, Any]: ...
    def cost(self, execution_id: str) -> Mapping[str, Any]: ...


def load_items(ref: str, root: Path = TEST_SETS) -> tuple[str, list[dict[str, Any]]]:
    import yaml  # noqa: PLC0415

    task, _, version = ref.partition("@")
    doc = yaml.safe_load(
        (root / task / version / "test-set.yaml").read_text(encoding="utf-8")
    )
    if f"{doc['task']}@{doc['version']}" != ref:
        raise SystemExit(
            f"{ref}: the test set names itself {doc['task']}@{doc['version']}"
        )
    return doc["task"], doc["items"]


def payload_for(
    item: Mapping[str, Any], asset_map: Mapping[str, str]
) -> dict[str, Any]:
    """The pipeline trigger input for one item: its prompt, aspect ratio and input asset."""
    out: dict[str, Any] = {"testItem": item["id"]}
    for key, wire in (("prompt", "prompt"), ("aspect_ratio", "aspectRatio")):
        if item.get(key):
            out[wire] = item[key]
    if item.get("input"):
        if item["input"] not in asset_map:
            raise SystemExit(
                f"{item['id']}: no asset ID for {item['input']} in --asset-map"
            )
        out["assetId"] = asset_map[item["input"]]
    return out


def run_item(
    client: Client,
    pipeline_id: str,
    item: Mapping[str, Any],
    asset_map: Mapping[str, str],
    *,
    poll_seconds: float = 10,
    timeout_seconds: float = 3600,
    sleep=time.sleep,
) -> Run:
    eid = client.start(pipeline_id, payload_for(item, asset_map))
    started = time.monotonic()
    deadline = started + timeout_seconds
    ex: Mapping[str, Any] = {}
    while time.monotonic() < deadline:
        ex = client.execution(eid)
        # A start is queued (202 queued: true): the record appears seconds later, and an
        # empty answer until then is not a failure. One that never appears is.
        if not ex and time.monotonic() - started > RECORD_GRACE_SECONDS:
            raise SystemExit(f"{item['id']}: execution {eid} was never recorded")
        if str(ex.get("status", "")).upper() in TERMINAL:
            break
        sleep(poll_seconds)
    status = str(ex.get("status", "TIMED_OUT")).upper()
    seconds = ex.get("durationSeconds")
    cost = None
    if status == "SUCCEEDED":
        c = client.cost(eid)
        # A model invocation without a price (self-hosted models are unpriced by design)
        # leaves the execution's cost incomplete: that is no cost, never a free one.
        priced = (
            c.get("totalCostUsd") is not None
            and not c.get("unpricedServices")
            and not c.get("modelUnpricedCount")
            and c.get("complete", True) is not False
        )
        if priced:
            cost = float(c["totalCostUsd"])
    return Run(
        item["id"], eid, status, None if seconds is None else float(seconds), cost
    )


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile, so a reviewer can find the value among the runs."""
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def build_evidence(
    runs: Sequence[Run],
    *,
    test_set: str,
    deployment: str,
    revision: str | None,
    profile: str | None,
    instance: str,
    downstream: str | None = None,
    serving_image: str | None = None,
    extra_metrics: Mapping[str, float] | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    if not runs:
        raise ValueError("no runs")
    cold, warm = runs[0], [r for r in runs[1:] if r.seconds is not None]
    metrics: dict[str, float] = {}
    if cold.seconds is not None:
        metrics["cold_start_seconds"] = round(cold.seconds, 1)
    if warm:
        secs = [r.seconds for r in warm if r.seconds is not None]
        metrics["p50_seconds"] = round(percentile(secs, 50), 1)
        metrics["p95_seconds"] = round(percentile(secs, 95), 1)
    if all(r.cost_usd is not None for r in runs):
        metrics["cost_per_item_usd"] = round(
            statistics.fmean(r.cost_usd for r in runs), 4
        )  # type: ignore[misc]
    metrics.update(extra_metrics or {})
    evidence: dict[str, Any] = {
        "deployment": deployment,
        "date": today or datetime.now(UTC).date().isoformat(),
    }
    if revision:
        evidence["revision"] = revision
    if profile:
        evidence["profile"] = profile
    if downstream:
        evidence["downstream"] = downstream
    evidence["instance_or_memory"] = instance
    if serving_image:
        evidence["serving_image"] = serving_image
    evidence |= {
        "test_set": test_set,
        "executions": [r.execution_id for r in runs],
        "errors": sum(1 for r in runs if r.status != "SUCCEEDED"),
        "metrics": metrics,
        # Left for the reviewer ("Signed off"); G21 refuses the entry until they are set.
        "reviewer": "TODO-reviewer",
        "signed_off_at": "TODO-date",
        "mr": "TODO-mr",
    }
    return evidence


class HttpClient:
    """The Media Lake API, with a bearer token from the environment (never logged)."""

    def __init__(self, base: str, token: str) -> None:
        self.base, self._token = base.rstrip("/"), token

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"{self.base}/{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 — operator-supplied API
            doc = json.loads(resp.read() or b"{}")
        return doc.get("data", doc)

    def start(self, pipeline_id: str, payload: Mapping[str, Any]) -> str:
        return self._call(
            "POST", f"pipelines/{pipeline_id}/executions", {"input": dict(payload)}
        )["executionId"]

    def execution(self, execution_id: str) -> Mapping[str, Any]:
        """The execution, or ``{}`` while a queued start is not recorded yet (404)."""
        try:
            return self._call("GET", f"pipelines/executions/{execution_id}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise

    def cost(self, execution_id: str) -> Mapping[str, Any]:
        return self._call("GET", f"pipelines/executions/{execution_id}/cost")


def main(argv: list[str] | None = None) -> int:
    import yaml  # noqa: PLC0415

    ap = argparse.ArgumentParser(
        description="Run a test set and print its trust_evidence block."
    )
    ap.add_argument("--test-set", required=True)
    ap.add_argument("--pipeline", required=True)
    ap.add_argument("--deployment", required=True)
    ap.add_argument("--instance", required=True, help="instance type or Lambda memory")
    ap.add_argument("--revision")
    ap.add_argument("--profile")
    ap.add_argument("--downstream", help="remote entries: the downstream provider used")
    ap.add_argument("--serving-image")
    ap.add_argument("--asset-map", type=Path)
    args = ap.parse_args(argv)
    base, token = os.environ.get("MEDIALAKE_API_URL"), os.environ.get("MEDIALAKE_TOKEN")
    if not (base and token):
        raise SystemExit("set MEDIALAKE_API_URL and MEDIALAKE_TOKEN")
    asset_map = json.loads(args.asset_map.read_text()) if args.asset_map else {}
    _task, items = load_items(args.test_set)
    client = HttpClient(base, token)
    runs = []
    for item in items:
        run = run_item(client, args.pipeline, item, asset_map)
        print(
            f"{run.item_id}: {run.status} {run.seconds}s cost={run.cost_usd}",
            file=sys.stderr,
        )
        runs.append(run)
    evidence = build_evidence(
        runs,
        test_set=args.test_set,
        deployment=args.deployment,
        revision=args.revision,
        profile=args.profile,
        instance=args.instance,
        downstream=args.downstream,
        serving_image=args.serving_image,
    )
    sys.stdout.write(yaml.safe_dump({"trust_evidence": evidence}, sort_keys=False))
    return 0 if evidence["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
