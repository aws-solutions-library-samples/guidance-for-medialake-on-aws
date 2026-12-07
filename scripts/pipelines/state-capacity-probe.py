#!/usr/bin/env python3
"""Capacity probe for a pipeline's state partitions.

The live-hour rollout has to show that ``maxConcurrentExecutions`` 50, about
one in-flight run per live source, keeps ``PipelineStateThrottled`` at 0. A deployment
has one or two real live sources, so this probe stands in for the other 48: it runs
``--sources`` concurrent workers against the deployed pipeline's own state partitions,
each one a synthetic hour group doing one live-hour run's state I/O every ``--period``
seconds, through the same ``medialake_node_core.state`` client the nodes use (same keys,
shards, conditional writes and throttle counting).

One synthetic run, per budget (classify, prepare, decide, ack):

1. ``get`` ``hour`` (classify);
2. ``get`` ``hour`` and ``readings`` (prepare);
3. ``update`` ``readings`` with this run's entries, then ``get`` ``hour`` and ``put`` it at
   the revision read, at ``--hour-kib`` (decide; 120 KiB keeps the row inline, the
   design's budgeted peak);
4. ``update`` ``hour`` (ack), and further ``hour`` updates up to ``--hour-writes`` in all
   (default 4: about the 460 write units a run budgets at 120 KiB).

**Where it writes.** Only the pipeline's **test namespace** (``t{epoch}``, the one test
runs use), so a deployed hour is never touched and every row expires within a
day even if the cleanup is skipped. Groups are ``capacity-probe-NNN``. The rows are
deleted at the end unless ``--keep``.

**What it reports** (JSON on stdout): runs completed, run latency p50/p95/max, per-op
counts, ``PipelineStateThrottled`` summed over the workers' stores, ``StateUnavailable``
and conflict counts, the write units a second it offered, and (unless
``--no-cloudwatch``) the table's ``ThrottledRequests`` and ``WriteThrottleEvents`` over the
window, read from CloudWatch. Exit status 1 when anything throttled.

Latency from a laptop includes the network round trip to the Region, so run times read
higher than from a Lambda; throughput per partition does not depend on it.

Usage (a test deployment; the pipeline id is the installed live-hour-interviews-incremental's)::

    uv run --project infra python scripts/pipelines/state-capacity-probe.py \\
        --profile <profile> --region us-east-1 \\
        --table <prefix>-dev-pipeline-trigger-state --tenant default \\
        --pipeline-id <pipeline id> --partitions 8 --epoch 1 \\
        --sources 50 --minutes 10 --period 60
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(_ROOT, "layers", "node-middleware-python", "python"))

from medialake_node_core.state import (  # noqa: E402
    StateRevisionConflict,
    StateStore,
    StateUnavailable,
)

GROUP_PREFIX = "capacity-probe-"
SLOTS = ("hour", "readings")


def _block(args: argparse.Namespace) -> dict[str, Any]:
    """The compiled ``state`` block of a node with the live-hour slots, in the test namespace."""
    return {
        "table": args.table,
        "tenant_id": args.tenant,
        "pipeline_id": args.pipeline_id,
        "partitions": args.partitions,
        "grouped": True,
        "ns": f"t{int(args.epoch)}",
        "scopes": {"pipeline": {"ttl_days": 1, "max_bytes": 4 * 1024 * 1024}},
        "overflow_bucket": "",
        "overflow_prefix": f"pipeline-state/{args.tenant}/{args.pipeline_id}/",
        "slots": {
            name: {"name": name, "access": "read_write", "sensitive": False} for name in SLOTS
        },
    }


def _hour_body(kib: int, run: int) -> dict[str, Any]:
    # Incompressible filler so the row costs what a real hour costs (1 WCU per KiB).
    filler = os.urandom(max(1, kib * 1024 - 512) // 2).hex()
    return {"schema": "capacity-probe/1", "run": run, "filler": filler}


class Worker(threading.Thread):
    def __init__(self, index: int, args: argparse.Namespace, table: Any, deadline: float):
        super().__init__(daemon=True)
        self.group = f"{GROUP_PREFIX}{index:03d}"
        self.args = args
        self.deadline = deadline
        self.store = StateStore(
            _block(args),
            run_group=self.group,
            ctx_tenant_id=args.tenant,
            execution_id=f"capacity-probe-{index}",
            instance_id="n_probe",
            node_id="state-capacity-probe",
            version="1.0.0",
            table=table,
        )
        self.run_seconds: list[float] = []
        self.ops: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()
        self.offered_wcu = 0

    def _one_run(self, run: int) -> None:
        scope = self.store.pipeline()
        scope.get("hour")
        self.ops["get"] += 1
        scope.get("hour")
        scope.get("readings")
        self.ops["get"] += 2
        entries = {f"{run}:{i}": {"t": run * 60 + i} for i in range(20)}

        def merge(current: dict[str, Any] | None) -> Any:
            readings = dict((current or {}).get("readings") or {})
            readings.update(entries)
            # Keep the document near --readings-kib, as a live hour's readings stay bounded.
            while len(json.dumps(readings)) > self.args.readings_kib * 1024:
                readings.pop(next(iter(readings)))
            return {"schema": "capacity-probe/1", "readings": readings}

        scope.update("readings", merge)
        self.ops["update"] += 1
        self.offered_wcu += self.args.readings_kib
        current = scope.get("hour")
        self.ops["get"] += 1
        revision = current.revision if current else 0
        try:
            scope.put("hour", _hour_body(self.args.hour_kib, run), expected_revision=revision)
        except StateRevisionConflict:
            self.errors["StateRevisionConflict"] += 1
        self.ops["put"] += 1
        self.offered_wcu += self.args.hour_kib
        # ack, and the other hour writes a run makes (classify's attempt and index flag,
        # a revision conflict's re-apply), up to --hour-writes in all.
        for step in range(max(0, self.args.hour_writes - 1)):
            scope.update("hour", lambda value, step=step: {**(value or {}), "acked": [run, step]})
            self.ops["update"] += 1
            self.offered_wcu += self.args.hour_kib

    def run(self) -> None:
        # Sources do not commit in step: spread the first runs over one period.
        time.sleep(random.uniform(0, self.args.period))
        run = 0
        while time.time() < self.deadline:
            started = time.time()
            run += 1
            try:
                self._one_run(run)
                self.run_seconds.append(time.time() - started)
            except StateUnavailable as exc:
                self.errors["StateUnavailable"] += 1
                self.errors[str(exc)[:80]] += 1
            except Exception as exc:  # noqa: BLE001 - the probe reports, never stops
                self.errors[type(exc).__name__] += 1
            time.sleep(max(0.0, self.args.period - (time.time() - started)))

    def cleanup(self) -> int:
        removed = 0
        scope = self.store.pipeline()
        for name in SLOTS:
            doc = scope.get(name)
            if doc is not None:
                scope.delete(name, expected_revision=doc.revision)
                removed += 1
        return removed


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(fraction * len(ordered)))], 3)


def _cloudwatch(session: Any, table: str, start: datetime, end: datetime) -> dict[str, Any]:
    client = session.client("cloudwatch")
    out: dict[str, Any] = {}
    for metric, extra in (
        ("ThrottledRequests", [{"Name": "Operation", "Value": "PutItem"}]),
        ("ThrottledRequests", [{"Name": "Operation", "Value": "GetItem"}]),
        ("ThrottledRequests", [{"Name": "Operation", "Value": "UpdateItem"}]),
        ("WriteThrottleEvents", []),
        ("ReadThrottleEvents", []),
    ):
        dims = [{"Name": "TableName", "Value": table}, *extra]
        resp = client.get_metric_statistics(
            Namespace="AWS/DynamoDB",
            MetricName=metric,
            Dimensions=dims,
            StartTime=start,
            EndTime=end + timedelta(minutes=2),
            Period=60,
            Statistics=["Sum"],
        )
        label = metric + (f":{extra[0]['Value']}" if extra else "")
        out[label] = int(sum(p["Sum"] for p in resp.get("Datapoints") or []))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--table", required=True, help="the pipeline trigger-state table")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--pipeline-id", required=True)
    parser.add_argument("--partitions", type=int, default=8)
    parser.add_argument("--epoch", type=int, default=1)
    parser.add_argument("--sources", type=int, default=50)
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--period", type=float, default=60, help="seconds between runs")
    parser.add_argument("--hour-kib", type=int, default=120)
    parser.add_argument("--readings-kib", type=int, default=8)
    parser.add_argument("--hour-writes", type=int, default=4, help="hour writes per run")
    parser.add_argument("--keep", action="store_true", help="leave the probe rows (TTL 1 day)")
    parser.add_argument("--no-cloudwatch", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.partitions <= 16:
        parser.error("--partitions must be from 1 to 16")
    if not 1 <= args.hour_kib < 128:
        parser.error("--hour-kib must stay under 128 so the row is inline (no S3 overflow)")
    if not 1 <= args.hour_writes <= 10:
        parser.error("--hour-writes must be from 1 to 10")
    if not 1 <= args.sources <= 1000:
        parser.error("--sources must be from 1 to 1000")

    import boto3  # noqa: PLC0415

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table = session.resource("dynamodb").Table(args.table)
    started_at = datetime.now(UTC)
    deadline = time.time() + args.minutes * 60
    workers = [Worker(i, args, table, deadline) for i in range(args.sources)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    ended_at = datetime.now(UTC)

    run_seconds = [s for w in workers for s in w.run_seconds]
    ops: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    counters: Counter[str] = Counter()
    for worker in workers:
        ops.update(worker.ops)
        errors.update(worker.errors)
        counters.update(worker.store.counters)
    elapsed = max(1.0, (ended_at - started_at).total_seconds())
    report: dict[str, Any] = {
        "table": args.table,
        "pipeline_id": args.pipeline_id,
        "namespace": f"t{args.epoch}",
        "partitions": args.partitions,
        "sources": args.sources,
        "period_seconds": args.period,
        "window": [started_at.isoformat(), ended_at.isoformat()],
        "runs": len(run_seconds),
        "run_seconds": {
            "p50": _percentile(run_seconds, 0.5),
            "p95": _percentile(run_seconds, 0.95),
            "max": round(max(run_seconds), 3) if run_seconds else None,
            "mean": round(statistics.mean(run_seconds), 3) if run_seconds else None,
        },
        "ops": dict(ops),
        "offered_write_units_per_second": round(sum(w.offered_wcu for w in workers) / elapsed, 1),
        "PipelineStateThrottled": int(counters.get("PipelineStateThrottled", 0)),
        "state_counters": dict(counters),
        "errors": dict(errors),
    }
    if not args.no_cloudwatch:
        try:
            report["cloudwatch"] = _cloudwatch(session, args.table, started_at, ended_at)
        except Exception as exc:  # noqa: BLE001 - metrics are evidence, not the verdict
            report["cloudwatch_error"] = f"{type(exc).__name__}: {exc}"
    if not args.keep:
        report["rows_removed"] = sum(worker.cleanup() for worker in workers)
    json.dump(report, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")
    return 1 if report["PipelineStateThrottled"] or errors.get("StateUnavailable") else 0


if __name__ == "__main__":
    raise SystemExit(main())
