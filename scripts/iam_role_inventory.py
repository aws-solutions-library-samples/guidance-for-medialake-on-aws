#!/usr/bin/env python3
"""Inventory every AWS::IAM::Role in a synthesized CDK cloud assembly.

Counts roles per stack and per *pattern* (CodeBuild project, CodeBuild trigger,
custom-resource provider framework, API deployment trigger, LogRetention, Lambda
factory function, ...) and reports groups of roles inside one stack whose trust
policy AND attached permissions are identical — those can be merged without
changing anyone's effective privilege.

Stdlib only, so it runs under any Python 3.11+.

Usage:
    # synth first (any account/region; nothing is deployed)
    CDK_OUTDIR=/tmp/ml-cdkout CDK_DEFAULT_ACCOUNT=111111111111 \\
        CDK_DEFAULT_REGION=us-east-1 uv run --project infra python infra/app.py
    python3 scripts/iam_role_inventory.py /tmp/ml-cdkout [--json out.json]
"""

from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import re
import sys

# Ordered: first match wins. Patterns match CDK-generated logical IDs.
PATTERNS: list[tuple[str, str]] = [
    ("cr-provider-framework", r"Providerframework(onEvent|isComplete|onTimeout)"),
    ("cr-provider-waiter-sfn", r"Providerwaiterstatemachine"),
    ("codebuild-trigger-poll", r"TriggerPollHandlerServiceRole"),
    (
        "codebuild-trigger-handler",
        r"BuildTrigger[A-Za-z0-9]*HandlerServiceRole|TriggerHandlerServiceRole",
    ),
    ("api-deployment-fn", r"(ApiDeployment|StageRedeploy)DeployFnServiceRole"),
    ("log-retention-singleton", r"^LogRetention"),
    ("s3-autodelete-singleton", r"AutoDeleteObjects"),
    ("bucket-deployment-singleton", r"CDKBucketDeployment"),
    ("aws-custom-resource-singleton", r"^AWS[0-9a-f]{20,}"),
    ("opensearch-category-role", r"OpenSearchPlatformCategoryRole"),
    ("lambda-factory-function", r"FunctionServiceRole"),
]


def _refs(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "Ref" and isinstance(v, str):
                yield v
            elif k == "Fn::GetAtt":
                yield v[0] if isinstance(v, list) else v.split(".")[0]
            else:
                yield from _refs(v)
    elif isinstance(obj, list):
        for i in obj:
            yield from _refs(i)


def _norm(doc) -> str:
    """Normalise a policy so per-construct logical IDs/hashes do not differ."""
    s = json.dumps(doc, sort_keys=True)
    s = re.sub(r'"Ref": "[A-Za-z0-9]+"', '"Ref":"X"', s)
    s = re.sub(r'\["[A-Za-z0-9]+", "Arn"\]', '["X","Arn"]', s)
    return re.sub(r"[0-9a-f]{8,}", "H", s)


def classify(lid: str, consumer_types: set[str]) -> str:
    for name, pat in PATTERNS:
        if re.search(pat, lid):
            return name
    if "AWS::CodeBuild::Project" in consumer_types:
        return "codebuild-project"
    if "AWS::StepFunctions::StateMachine" in consumer_types:
        return "step-functions"
    if "AWS::Lambda::Function" in consumer_types or "ServiceRole" in lid:
        return "other-lambda"
    return "other-service-role"


def inventory(out_dir: str) -> tuple[list[dict], list[dict]]:
    roles: list[dict] = []
    dupes: list[dict] = []
    for tpl in sorted(glob.glob(os.path.join(out_dir, "*.template.json"))):
        stack = os.path.basename(tpl)[: -len(".template.json")]
        res = json.load(open(tpl)).get("Resources", {})
        consumers: dict[str, set[str]] = collections.defaultdict(set)
        for r in res.values():
            for ref in set(_refs(r.get("Properties", {}))):
                consumers[ref].add(r["Type"])
        perms: dict[str, list[str]] = {}
        for lid, r in res.items():
            if r["Type"] != "AWS::IAM::Role":
                continue
            p = r.get("Properties", {})
            perms[lid] = [
                _norm(p.get("AssumeRolePolicyDocument")),
                _norm(p.get("ManagedPolicyArns", [])),
            ]
            perms[lid] += [
                _norm(x.get("PolicyDocument")) for x in p.get("Policies", [])
            ]
            roles.append(
                {
                    "stack": stack,
                    "logical_id": lid,
                    "kind": classify(lid, consumers[lid]),
                }
            )
        for r in res.values():
            if r["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
                for role in r["Properties"].get("Roles", []):
                    rid = role.get("Ref") if isinstance(role, dict) else None
                    if rid in perms:
                        perms[rid].append(
                            _norm(r["Properties"]["PolicyDocument"]["Statement"])
                        )
        groups: dict[str, list[str]] = collections.defaultdict(list)
        for lid, ps in perms.items():
            groups[hashlib.sha1("|".join(sorted(ps)).encode()).hexdigest()].append(lid)
        kinds = {x["logical_id"]: x["kind"] for x in roles if x["stack"] == stack}
        for members in groups.values():
            if len(members) > 1:
                dupes.append(
                    {
                        "stack": stack,
                        "kind": kinds[members[0]],
                        "count": len(members),
                        "example": members[0],
                    }
                )
    return roles, dupes


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("cdk_out", help="Synthesized cloud assembly directory")
    ap.add_argument("--json", help="Also write the full inventory to this file")
    args = ap.parse_args()
    if not glob.glob(os.path.join(args.cdk_out, "*.template.json")):
        print(
            f"No *.template.json found in {args.cdk_out} — run a synth first.",
            file=sys.stderr,
        )
        return 1

    roles, dupes = inventory(args.cdk_out)
    short = lambda s: s.split("-", 2)[-1]  # noqa: E731 — drop "{prefix}-{env}-"

    print(f"TOTAL AWS::IAM::Role: {len(roles)}\n\nBy pattern:")
    for k, n in collections.Counter(r["kind"] for r in roles).most_common():
        print(f"  {n:5d}  {k}")
    print("\nBy stack:")
    for s, n in collections.Counter(r["stack"] for r in roles).most_common():
        print(f"  {n:5d}  {short(s)}")
    removable = sum(d["count"] - 1 for d in dupes)
    print(
        f"\nIdentical-permission groups (same stack) — {removable} roles mergeable with no privilege change:"
    )
    for d in sorted(dupes, key=lambda d: -d["count"]):
        print(
            f"  {d['count']:3d}x  {short(d['stack']):28s} {d['kind']:28s} e.g. {d['example'][:60]}"
        )

    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"roles": roles, "identical_groups": dupes}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
