#!/usr/bin/env python3
"""Tear down every runtime model and location before the home stacks go.

Run it BEFORE destroying the home ``ModelRuntimeStack``:

    python3 scripts/model_runtime/teardown_runtime_models.py \\
        --profile <aws-profile> --region <region> --prefix <prefix> --environment <env>

1. Uninstall every Model that is not ``removed`` (the ``deploy-model`` worker's ``uninstall``:
   each Deployment is drained, deleted and verified, in home or through its location's agent,
   and each replica is deleted the same way).
2. Wait until every Model is ``removed``, or the timeout.
3. Decommission every satellite location that is not ``decommissioned`` (``modelctl-api``
   invoked directly with the caller's IAM identity; the location worker verifies an empty
   registry before it deletes the foundation and releases the satellite).
4. Wait until every location is ``decommissioned``, or the timeout.

It never claims a clean teardown it did not verify. It exits 1 and lists every Model,
Deployment and location still ``removing``, ``cleanup_pending`` or ``cleanup_abandoned``.
``--dry-run`` prints what it would do and changes nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

HOME = "home"
TERMINAL_MODEL = "removed"
TERMINAL_LOCATION = "decommissioned"
STUCK = ("cleanup_pending", "cleanup_abandoned")
#: How the Lambda client waits for a synchronous invoke. modelctl-deploy-model may run for
#: its full 300 s timeout (an uninstall waits up to 90 s for an endpoint delete), so the
#: read timeout must outlast it; botocore's default 60 s cut the call off mid-uninstall.
#: No retries: a retried uninstall is redundant, and the run polls the table for the result.
LAMBDA_CLIENT_CONFIG = {
    "connect_timeout": 10,
    "read_timeout": 310,
    "retries": {"total_max_attempts": 1},
}


@dataclass
class Report:
    models_left: list[str] = field(default_factory=list)
    deployments_stuck: list[str] = field(default_factory=list)
    locations_left: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.models_left or self.deployments_stuck or self.locations_left)


def _s(item: dict[str, Any], key: str) -> str:
    value = item.get(key) or {}
    return str(value.get("S", "")) if isinstance(value, dict) else str(value)


class Table:
    """The few runtime-table reads the teardown needs (raw ``dynamodb`` client)."""

    def __init__(self, client: Any, name: str) -> None:
        self.client, self.name = client, name

    def _query(self, **kwargs: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            page = self.client.query(TableName=self.name, **kwargs)
            out += page.get("Items", [])
            if not page.get("LastEvaluatedKey"):
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def location_ids(self) -> list[str]:
        rows = self._query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": "LOCATIONS"}},
        )
        return sorted({_s(r, "location_id") for r in rows if _s(r, "location_id")})

    def installation_ids(self) -> list[str]:
        ids: set[str] = set()
        for loc in [HOME, *self.location_ids()]:
            for row in self._query(
                IndexName="location-index",
                KeyConditionExpression="location_id = :l AND item_kind = :k",
                ExpressionAttributeValues={":l": {"S": loc}, ":k": {"S": "deployment"}},
            ):
                ids.add(_s(row, "installation_id"))
        return sorted(i for i in ids if i)

    def partition(self, installation_id: str) -> list[dict[str, Any]]:
        return self._query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": f"MODEL#{installation_id}"}},
            ConsistentRead=True,
        )

    def location(self, location_id: str) -> dict[str, Any] | None:
        out = self.client.get_item(
            TableName=self.name,
            Key={"PK": {"S": f"LOCATION#{location_id}"}, "SK": {"S": "LOCATION"}},
            ConsistentRead=True,
        )
        return out.get("Item")


def model_status(items: list[dict[str, Any]]) -> str:
    model = next((i for i in items if _s(i, "SK") == "MODEL"), None)
    return _s(model, "aggregate_status") if model else TERMINAL_MODEL


def stuck_deployments(installation_id: str, items: list[dict[str, Any]]) -> list[str]:
    return [
        f"{installation_id}/{_s(i, 'deployment_id')} at {_s(i, 'location_id')}: {_s(i, 'status')}"
        for i in items
        if _s(i, "SK").startswith("DEPLOYMENT#") and _s(i, "status") in STUCK
    ]


class Teardown:
    def __init__(
        self,
        *,
        table: Table,
        invoke: Callable[[str, dict[str, Any]], dict[str, Any]],
        functions: dict[str, str],
        dry_run: bool,
        timeout_s: float,
        poll_s: float = 30,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self.table, self.invoke, self.fn = table, invoke, functions
        self.dry_run, self.timeout_s, self.poll_s = dry_run, timeout_s, poll_s
        self.sleep, self.clock, self.log = sleep, clock, log
        self.run_id = uuid.uuid4().hex[:12]

    def _wait(self, done: Callable[[], bool]) -> bool:
        deadline = self.clock() + self.timeout_s
        while True:
            if done():
                return True
            if self.dry_run or self.clock() >= deadline:
                return False
            self.sleep(self.poll_s)

    def uninstall_all(self) -> list[str]:
        live = [
            iid
            for iid in self.table.installation_ids()
            if model_status(self.table.partition(iid)) != TERMINAL_MODEL
        ]
        for iid in live:
            self.log(f"uninstall {iid}" + (" (dry run)" if self.dry_run else ""))
            if not self.dry_run:
                self.invoke(
                    self.fn["deploy_model"],
                    {"action": "uninstall", "installationId": iid},
                )
        return live

    def decommission_all(self) -> list[str]:
        targets = []
        for loc in self.table.location_ids():
            item = self.table.location(loc)
            if item is None or _s(item, "status") == TERMINAL_LOCATION:
                continue
            targets.append(loc)
            self.log(f"decommission {loc}" + (" (dry run)" if self.dry_run else ""))
            if not self.dry_run:
                out = self.invoke(
                    self.fn["api"], _api_event("DELETE", loc, self.run_id)
                )
                if int(out.get("statusCode", 500)) >= 400:
                    self.log(f"  refused: {str(out.get('body'))[:300]}")
        return targets

    def run(self) -> Report:
        report = Report()
        models = self.uninstall_all()

        def models_done() -> bool:
            return all(
                model_status(self.table.partition(i)) == TERMINAL_MODEL for i in models
            )

        self._wait(models_done)
        for iid in models:
            items = self.table.partition(iid)
            if model_status(items) != TERMINAL_MODEL:
                report.models_left.append(f"{iid}: {model_status(items)}")
            report.deployments_stuck += stuck_deployments(iid, items)
        if report.models_left:
            # A location with a live Model is refused anyway; say so instead of trying.
            self.log("models are not all removed: locations are left in place")
            report.locations_left = [
                f"{loc}: not attempted"
                for loc in self.table.location_ids()
                if _s(self.table.location(loc) or {}, "status") != TERMINAL_LOCATION
            ]
            return report
        locations = self.decommission_all()

        def locations_done() -> bool:
            return all(
                _s(self.table.location(loc) or {}, "status") in ("", TERMINAL_LOCATION)
                for loc in locations
            )

        self._wait(locations_done)
        for loc in locations:
            status = _s(self.table.location(loc) or {}, "status")
            if status not in ("", TERMINAL_LOCATION):
                report.locations_left.append(f"{loc}: {status}")
        return report


def _api_event(method: str, location_id: str, run_id: str) -> dict[str, Any]:
    """An API Gateway proxy event for ``modelctl-api``, as an administrator's request."""
    path = f"/models/runtime/locations/{location_id}"
    return {
        "httpMethod": method,
        "path": path,
        "resource": "/models/runtime/{proxy+}",
        "pathParameters": {"proxy": f"locations/{location_id}"},
        "queryStringParameters": None,
        "headers": {"Idempotency-Key": f"teardown-{run_id}-{location_id}"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "v1",
            "requestId": f"teardown-{run_id}",
            "httpMethod": method,
            "path": path,
            "resourcePath": "/models/runtime/{proxy+}",
            "authorizer": {
                "claims": {
                    "sub": "teardown",
                    "custom:tenant_id": "PLATFORM",
                    "custom:permissions": "platform.locations:manage",
                    "cognito:groups": "",
                }
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile")
    parser.add_argument("--region", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--timeout-minutes", type=float, default=60)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    import boto3  # noqa: PLC0415 - not needed by the unit tests

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    from botocore.config import Config  # noqa: PLC0415 - not needed by the unit tests

    lam = session.client("lambda", config=Config(**LAMBDA_CLIENT_CONFIG))
    base = f"{args.prefix}-{args.environment}"

    def invoke(function: str, payload: dict[str, Any]) -> dict[str, Any]:
        out = lam.invoke(
            FunctionName=function,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload),
        )
        return json.loads(out["Payload"].read() or b"{}")

    teardown = Teardown(
        table=Table(session.client("dynamodb"), f"{base}-models-runtime"),
        invoke=invoke,
        functions={
            "deploy_model": f"{base}-modelctl-deploy-model",
            "api": f"{base}-modelctl-api",
        },
        dry_run=args.dry_run,
        timeout_s=args.timeout_minutes * 60,
    )
    report = teardown.run()
    if report.clean:
        print("runtime models and locations: clean")
        return 0
    print("runtime-model teardown is NOT clean:", file=sys.stderr)
    for line in [
        *report.models_left,
        *report.deployments_stuck,
        *report.locations_left,
    ]:
        print(f"  {line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
