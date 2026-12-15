#!/usr/bin/env python3
"""Backfill ``pipeline_lineage_id`` on run rows written before runs carried one.

The Execution History pipeline filter groups runs by pipeline lineage (see
``backend/src/pipelines/domain/pipeline_lineage.py``). A run gets its lineage when
the run is first seen, so a run recorded before that has none, and its search
document falls back to its own pipeline id. For a pipeline installed from a
template that is a different group from the one its new runs land in.

This sets the lineage on each such row from the run's pipeline as the pipelines
table holds it now. A run whose pipeline is gone keeps its pipeline id as its
lineage: nothing records which template that pipeline came from.

* Dry run by default; ``--apply`` writes.
* Additive: an Update that sets the one attribute, conditioned on the row still
  having none. A second run finds nothing to do.
* Each write goes through the table's stream, so the search document follows.
* One Scan over the executions table. It runs once per environment, by hand.

Usage:
    scripts/backfill-run-pipeline-lineage.py \\
        --executions-table <prefix>-<env>-pipeline-executions \\
        --pipelines-table <prefix>-<env>-pipelines \\
        [--profile <aws-profile>] [--region us-east-1] [--apply]
"""

from __future__ import annotations

import argparse
import collections
import sys

import boto3
from botocore.exceptions import ClientError

TEMPLATE_LINEAGE_PREFIX = "template:"


def lineage_of(pipeline_id: str, source_template_id: str | None) -> str:
    """Mirror of ``domain.pipeline_lineage.pipeline_lineage_id``."""
    if source_template_id:
        return f"{TEMPLATE_LINEAGE_PREFIX}{source_template_id}"
    return pipeline_id


def is_run_row(item: dict) -> bool:
    """``EXEC#{execution_id}`` exactly: the run row, not one of its sub-rows."""
    sk = str(item.get("SK", ""))
    return sk.startswith("EXEC#") and "#" not in sk[len("EXEC#") :]


def scan(table, **kwargs):
    while True:
        page = table.scan(**kwargs)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--executions-table", required=True)
    parser.add_argument("--pipelines-table", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--apply", action="store_true", help="write (default: dry run)")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    dynamodb = session.resource("dynamodb")
    executions = dynamodb.Table(args.executions_table)
    pipelines = dynamodb.Table(args.pipelines_table)

    templates: dict[tuple[str, str], str | None] = {}

    def template_of(tenant_id: str, pipeline_id: str) -> str | None:
        key = (tenant_id, pipeline_id)
        if key not in templates:
            item = pipelines.get_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": f"PIPELINE#{pipeline_id}"},
                ProjectionExpression="source_template_id",
            ).get("Item")
            templates[key] = (item or {}).get("source_template_id")
        return templates[key]

    planned: collections.Counter[str] = collections.Counter()
    written = skipped = 0
    rows = scan(
        executions,
        ProjectionExpression="PK, SK, tenant_id, pipeline_id, pipeline_lineage_id",
    )
    for item in rows:
        if not is_run_row(item) or item.get("pipeline_lineage_id"):
            continue
        tenant_id = str(item.get("tenant_id", ""))
        pipeline_id = str(item.get("pipeline_id", ""))
        if not tenant_id or not pipeline_id:
            skipped += 1
            continue
        lineage = lineage_of(pipeline_id, template_of(tenant_id, pipeline_id))
        planned[lineage] += 1
        if not args.apply:
            continue
        try:
            executions.update_item(
                Key={"PK": item["PK"], "SK": item["SK"]},
                UpdateExpression="SET pipeline_lineage_id = :lineage",
                ConditionExpression=(
                    "attribute_exists(PK) AND attribute_not_exists(pipeline_lineage_id)"
                ),
                ExpressionAttributeValues={":lineage": lineage},
            )
            written += 1
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            skipped += 1

    for lineage, count in planned.most_common():
        print(f"{count:>7}  {lineage}")
    mode = "written" if args.apply else "would write (dry run)"
    print(
        f"{sum(planned.values())} run rows need a lineage; {written} {mode}; {skipped} skipped"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
