#!/usr/bin/env python3
"""Backfill the deployment index entry on agent deployment rows.

Deployment rows written before the deployment health worker carry no GSI1
entry (``TENANT#platform#DEPLOYMENTS``), so the worker cannot see them. This
adds ``GSI1PK``, ``GSI1SK`` and ``deployment_owner`` to each such row, taking
the owner from the row's own partition key (``TENANT#{owner}#REG#agents``).

* Dry run by default; ``--apply`` writes.
* Additive: an Update that sets only the three attributes, conditioned on the
  row still being a deployment without an index entry. A second run finds
  nothing to do.
* One Scan over the agents table, filtered to deployment rows. It runs once
  per environment, by hand, never in a request path.

Usage:
    scripts/backfill-agent-deployment-index.py --table <prefix>-<env>-agents \\
        [--profile <aws-profile>] [--region us-east-1] [--apply]
"""

from __future__ import annotations

import argparse
import os
import re
import sys

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

INDEX_PK = "TENANT#platform#DEPLOYMENTS"
_PK = re.compile(r"^TENANT#(?P<owner>[^#]+)#REG#agents$")
_SK = re.compile(r"^(?P<agent>[^#]+)#DEP#(?P<dep>.+)$")


def plan(items):
    """The (key, owner, index sort key) to write for each row needing it."""
    for item in items:
        if item.get("record_type") != "fabric_deployment" or item.get("GSI1PK"):
            continue
        pk, sk = _PK.match(item["PK"]), _SK.match(item["SK"])
        if not pk or not sk:
            continue
        owner = pk["owner"]
        yield (
            {"PK": item["PK"], "SK": item["SK"]},
            owner,
            f"{owner}#{sk['agent']}#{sk['dep']}",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--table", required=True)
    parser.add_argument("--profile")
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table = session.resource("dynamodb").Table(args.table)
    items, kwargs = [], {"FilterExpression": Attr("record_type").eq("fabric_deployment")}
    while True:
        resp = table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        if not resp.get("LastEvaluatedKey"):
            break
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    todo = list(plan(items))
    print(f"{len(items)} deployment rows, {len(todo)} without an index entry")
    for key, owner, sort_key in todo:
        print(f"{'write' if args.apply else 'would write'} {key['PK']} {key['SK']} -> {sort_key}")
        if not args.apply:
            continue
        try:
            table.update_item(
                Key=key,
                UpdateExpression="SET GSI1PK = :pk, GSI1SK = :sk, deployment_owner = :o",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(GSI1PK)",
                ExpressionAttributeValues={":pk": INDEX_PK, ":sk": sort_key, ":o": owner},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
