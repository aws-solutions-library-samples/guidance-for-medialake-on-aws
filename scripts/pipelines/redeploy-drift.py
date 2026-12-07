#!/usr/bin/env python3
"""Redeploy every DEPLOYED pipeline whose trigger Lambda has drifted from the current code.

Why this exists
---------------
Each pipeline owns its own trigger Lambda, created by the deploy worker and refreshed
ONLY when that pipeline is redeployed. A change to the trigger worker — the
correlation fallback, the dedicated trigger role, the bookkeeping tables in its env,
the compound-trigger state machine — is therefore inert for every already-deployed
pipeline until someone redeploys it, and there was no bulk way to do that. This
script is that way.

What "drift" means (any one is enough)
--------------------------------------
* the function's role is not the dedicated ``…-pipe-role-…-trigger`` role;
* the env lacks ``EXECUTIONS_TABLE`` (the run-group gate / execution stamp are dead);
* the env lacks ``TRIGGER_STATE_TABLE``;
* ``--artifact-key`` was given and the function's code was not deployed from it
  (compared through the artifact's S3 ETag → Lambda ``CodeSha256`` is not derivable,
  so we compare the deploy-time ``artifact_key`` tag the provisioner stamps when
  present, else treat unknown as drift with ``--assume-stale``).

How it redeploys
----------------
Exactly what ``POST /pipelines/{id}/deploy`` does: take the optimistic lock on the
pipeline row (``status == deployed AND version_token == <read>`` → ``initializing``
with a fresh token) and async-invoke the deploy worker with ``action=deploy``. A row
that loses the race is reported and skipped, never forced.

Safety
------
Dry-run by default. ``--apply`` performs the redeploys. ``--limit N`` bounds a run.
Each redeploy is a full TIER 1–4 pass (minutes per pipeline, ~13 concurrent by the
worker's own throttling), so apply in batches on a busy environment.

Usage
-----
    uv run --extra dev python scripts/pipelines/redeploy-drift.py \\
        --profile <profile> --region us-east-1 --prefix ml2 --env dev            # report
    uv run --extra dev python scripts/pipelines/redeploy-drift.py \\
        --profile <profile> --region us-east-1 --prefix ml2 --env dev --apply    # do it
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import boto3
from botocore.exceptions import ClientError

DEPLOYED = "deployed"
INITIALIZING = "initializing"


@dataclass
class Drift:
    pipeline_id: str
    tenant_id: str
    name: str
    version_token: str
    trigger_lambda_arn: str
    reasons: list[str] = field(default_factory=list)

    @property
    def drifted(self) -> bool:
        return bool(self.reasons)


def _scan_deployed(ddb, table_name: str) -> list[dict]:
    """Every ``PIPELINE#`` row whose status is deployed. Full scan; the table is small."""
    table = ddb.Table(table_name)
    items: list[dict] = []
    kwargs: dict = {
        "FilterExpression": "begins_with(SK, :sk) AND #s = :deployed AND NOT contains(SK, :ver) AND NOT contains(SK, :draft)",
        "ExpressionAttributeNames": {"#s": "status"},
        "ExpressionAttributeValues": {
            ":sk": "PIPELINE#",
            ":deployed": DEPLOYED,
            ":ver": "#VERSION#",
            ":draft": "#DRAFT#",
        },
    }
    while True:
        page = table.scan(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _inspect(lam, item: dict, *, artifact_key: str, assume_stale: bool) -> Drift:
    manifest = item.get("resource_manifest") or "{}"
    if isinstance(manifest, str):
        manifest = json.loads(manifest)
    drift = Drift(
        pipeline_id=str(item.get("pipeline_id") or str(item["SK"]).split("#", 1)[1]),
        tenant_id=str(item.get("tenant_id") or str(item["PK"]).split("#", 1)[1]),
        name=str(item.get("name") or ""),
        version_token=str(item.get("version_token") or ""),
        trigger_lambda_arn=str(manifest.get("trigger_lambda_arn") or ""),
    )
    if not drift.trigger_lambda_arn:
        # No trigger Lambda (schedule-less manual pipelines still have one; a
        # pipeline with no trigger node has none) — nothing to drift.
        return drift
    try:
        cfg = lam.get_function(FunctionName=drift.trigger_lambda_arn)["Configuration"]
    except ClientError as exc:
        drift.reasons.append(f"get_function failed: {exc.response['Error']['Code']}")
        return drift

    role = str(cfg.get("Role") or "")
    if not role.split("/")[-1].endswith("-trigger"):
        drift.reasons.append("runs as the shared node role, not the dedicated trigger role")
    env = (cfg.get("Environment") or {}).get("Variables") or {}
    for key in ("EXECUTIONS_TABLE", "RUN_GROUPS_TABLE", "TRIGGER_STATE_TABLE"):
        if not env.get(key):
            drift.reasons.append(f"env lacks {key}")
    if artifact_key:
        tags = lam.list_tags(Resource=cfg["FunctionArn"]).get("Tags", {})
        deployed_key = tags.get("ArtifactKey", "")
        if deployed_key and deployed_key != artifact_key:
            drift.reasons.append(f"code artifact {deployed_key} != current {artifact_key}")
        elif not deployed_key and assume_stale:
            drift.reasons.append("code artifact unknown (no ArtifactKey tag); assumed stale")
    return drift


def _redeploy(ddb, lam, table_name: str, deploy_fn_arn: str, d: Drift) -> str:
    """Take the API's optimistic lock, then async-invoke the deploy worker."""
    table = ddb.Table(table_name)
    new_token = uuid.uuid4().hex
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    try:
        table.update_item(
            Key={"PK": f"TENANT#{d.tenant_id}", "SK": f"PIPELINE#{d.pipeline_id}"},
            UpdateExpression="SET #status = :init, #updated_at = :now, #vt = :new",
            ConditionExpression="#status = :deployed AND #vt = :expected",
            ExpressionAttributeNames={
                "#status": "status",
                "#updated_at": "updated_at",
                "#vt": "version_token",
            },
            ExpressionAttributeValues={
                ":init": INITIALIZING,
                ":deployed": DEPLOYED,
                ":now": now,
                ":new": new_token,
                ":expected": d.version_token,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "skipped: lost the lock (status or token moved)"
        raise
    lam.invoke(
        FunctionName=deploy_fn_arn,
        InvocationType="Event",
        Payload=json.dumps(
            {
                "action": "deploy",
                "pipeline_id": d.pipeline_id,
                "tenant_id": d.tenant_id,
                "version_token": new_token,
                "user_id": "redeploy-drift",
            }
        ).encode("utf-8"),
    )
    return f"redeploy enqueued (token {new_token[:8]}…)"


def _resolve(ssm, prefix: str, env: str, suffix: str) -> str:
    return ssm.get_parameter(Name=f"/{prefix}/{env}/pipelines/{suffix}")["Parameter"]["Value"]


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--profile", required=True)
    ap.add_argument("--region", required=True)
    ap.add_argument("--prefix", required=True, help="resource prefix, e.g. ml2")
    ap.add_argument("--env", required=True, help="environment, e.g. dev")
    ap.add_argument("--apply", action="store_true", help="perform the redeploys (default: report)")
    ap.add_argument("--limit", type=int, default=0, help="redeploy at most N pipelines")
    ap.add_argument(
        "--artifact-key",
        default="",
        help="current trigger artifact S3 key; when given, a different deployed key is drift",
    )
    ap.add_argument(
        "--assume-stale",
        action="store_true",
        help="with --artifact-key: treat an untagged function as stale",
    )
    ap.add_argument("--tenant", default="", help="restrict to one tenant id")
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    ssm = session.client("ssm")
    ddb = session.resource("dynamodb")
    lam = session.client("lambda")

    pipelines_table = _resolve(ssm, args.prefix, args.env, "pipelines-table-name")
    deploy_fn_arn = ssm.get_parameter(
        Name=f"/{args.prefix}/{args.env}/pipelines/deploy-worker-arn"
    )["Parameter"]["Value"]

    rows = _scan_deployed(ddb, pipelines_table)
    if args.tenant:
        rows = [r for r in rows if str(r.get("PK", "")).endswith(f"#{args.tenant}")]
    drifts = [
        _inspect(lam, r, artifact_key=args.artifact_key, assume_stale=args.assume_stale)
        for r in rows
    ]
    drifted = [d for d in drifts if d.drifted]

    print(
        f"deployed pipelines: {len(drifts)}   drifted: {len(drifted)}   mode: {'APPLY' if args.apply else 'dry-run'}"
    )
    for d in drifted:
        print(f"- {d.pipeline_id}  [{d.tenant_id}]  {d.name}")
        for reason in d.reasons:
            print(f"    · {reason}")

    if not args.apply or not drifted:
        return 0

    todo = drifted[: args.limit] if args.limit else drifted
    print(f"\nredeploying {len(todo)} pipeline(s)…")
    for d in todo:
        outcome = _redeploy(ddb, lam, pipelines_table, deploy_fn_arn, d)
        print(f"- {d.pipeline_id}: {outcome}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
