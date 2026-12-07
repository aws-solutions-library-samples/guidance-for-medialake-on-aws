#!/usr/bin/env python3
"""Post-deploy completeness gate: every synthesized stack must exist and be COMPLETE.

**The failure this catches.** ``cdk deploy 'prefix-*'`` aborts on the first stack
failure and simply never attempts the rest. On a fresh account that once left 3 of
41 stacks (UsersServiceStack among them) silently undeployed: 38 stacks reported
CREATE_COMPLETE, the environment LOOKED deployed, and every login failed — the
Cognito PreTokenGeneration Lambda reads the users table the missing stack owns, so
tokens carried no ``custom:tenant_id`` and every API call 401'd. Nothing reported
the gap.

This gate compares the stack list CDK actually synthesized (the
``aws:cloudformation:stack`` artifacts in ``cdk.out/manifest.json``) against
``cloudformation:DescribeStacks``, and fails loudly when a synthesized stack is
missing or not in a ``*_COMPLETE`` state. One DescribeStacks pass — seconds, not
minutes.

RECOVERY NOTE, because it is documented nowhere else: a stack stuck in
``ROLLBACK_COMPLETE`` cannot be updated. It must be DELETED first
(``aws cloudformation delete-stack --stack-name <name>``) and then re-created by
the next deploy. ``UPDATE_ROLLBACK_COMPLETE`` on the other hand IS updatable.

Usage:
    scripts/check-deploy-completeness.py --profile <profile> [--manifest cdk.out/manifest.json]
    scripts/check-deploy-completeness.py --profile <profile> --prefix <prefix>-dev
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    import boto3
except ImportError:  # pragma: no cover
    print("boto3 is required (run through infra/.venv or uv)", file=sys.stderr)
    raise

#: States that mean "this stack is fine". Everything else — including absence —
#: fails the gate. ROLLBACK_COMPLETE is NOT fine: the stack's resources were
#: rolled back to nothing and the stack must be deleted before it can be
#: re-created.
_HEALTHY_STATES = frozenset(
    {
        "CREATE_COMPLETE",
        "UPDATE_COMPLETE",
        "IMPORT_COMPLETE",
        "UPDATE_ROLLBACK_COMPLETE",  # updatable — previous version still standing
    }
)


def synthesized_stacks(manifest_path: Path) -> list[str]:
    """Stack names CDK synthesized, from the cloud-assembly manifest."""
    return sorted(stack_regions(manifest_path))


def stack_regions(manifest_path: Path) -> dict[str, str | None]:
    """{stack_name: region} from each artifact's ``aws://<account>/<region>`` environment.

    ``None`` for an environment-agnostic stack (``unknown-region``), which is looked up
    in the gate's own region. A stack pinned elsewhere (EdgeStack is always us-east-1,
    for CloudFront's WAF and certificate) is looked up in its region: queried in the
    gate's region it is never found and reads as "not deployed".
    """
    manifest = json.loads(manifest_path.read_text())
    out: dict[str, str | None] = {}
    for artifact_id, artifact in manifest.get("artifacts", {}).items():
        if artifact.get("type") == "aws:cloudformation:stack":
            props = artifact.get("properties", {})
            region = str(artifact.get("environment", "")).rsplit("/", 1)[-1]
            out[props.get("stackName", artifact_id)] = (
                None if not region or region.startswith("unknown") else region
            )
    return out


def synthesized_accounts(manifest_path: Path) -> set[str]:
    """Accounts the stacks were synthesized for, from ``aws://<account>/<region>``.

    Environment-agnostic stacks (``unknown-account``) contribute nothing.
    """
    manifest = json.loads(manifest_path.read_text())
    accounts: set[str] = set()
    for artifact in manifest.get("artifacts", {}).values():
        if artifact.get("type") == "aws:cloudformation:stack":
            env = str(artifact.get("environment", ""))
            parts = env.removeprefix("aws://").split("/")
            if len(parts) == 2 and parts[0].isdigit():
                accounts.add(parts[0])
    return accounts


def account_mismatch(expected: set[str], caller_account: str) -> str | None:
    """A refusal message when the credentials cannot see the synthesized stacks.

    Reading the wrong account finds none of the stacks, and the gate would report
    every one of them as "not deployed" — a false alarm that looks exactly like the
    partial deploy it exists to catch.
    """
    if not expected or caller_account in expected:
        return None
    return (
        f"FAIL: wrong account. The credentials are for account {caller_account}, but the "
        f"stacks were synthesized for {', '.join(sorted(expected))}. Pass the profile for "
        "that account (PROFILE=<name> or AWS_PROFILE=<name>); nothing was checked."
    )


def deployed_stacks(session) -> dict[str, str]:
    """{stack_name: status} for every stack in the account/region."""
    client = session.client("cloudformation")
    statuses: dict[str, str] = {}
    paginator = client.get_paginator("describe_stacks")
    for page in paginator.paginate():
        for stack in page["Stacks"]:
            statuses[stack["StackName"]] = stack["StackStatus"]
    return statuses


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="AWS profile")
    parser.add_argument("--region", default=None)
    parser.add_argument(
        "--manifest",
        default="cdk.out/manifest.json",
        help="cloud-assembly manifest (default: cdk.out/manifest.json)",
    )
    parser.add_argument(
        "--prefix",
        default=None,
        help="Only check synthesized stacks whose name starts with this prefix",
    )
    args = parser.parse_args()

    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        print(
            f"FAIL: {manifest_path} not found — run this from the repo root after "
            "a cdk deploy/synth (the gate compares what was SYNTHESIZED against "
            "what is DEPLOYED, so it needs the cloud assembly).",
            file=sys.stderr,
        )
        return 2

    expected = synthesized_stacks(manifest_path)
    if args.prefix:
        expected = [s for s in expected if s.startswith(args.prefix)]
    if not expected:
        print("FAIL: no stack artifacts found in the manifest", file=sys.stderr)
        return 2

    # Region must be resolved explicitly. With `region_name=None` this falls through to the
    # profile's configured region, and a profile that has none (or one pointing elsewhere)
    # makes the check query the WRONG region, find nothing, and report every stack as "not
    # deployed at all" — failing `make deploy` immediately after a completely successful
    # 42-stack deploy. A safety check that cries wolf is worse than no check, because the
    # real signal it exists to raise (a mid-run failure silently aborting the remaining
    # stacks) becomes indistinguishable from the noise.
    region = args.region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    session = boto3.Session(profile_name=args.profile, region_name=region)
    if session.region_name is None:
        print(
            "FAIL: no region resolved (pass --region, or set AWS_REGION); refusing to guess",
            file=sys.stderr,
        )
        return 2
    caller_account = session.client("sts").get_caller_identity()["Account"]
    print(f"Reading account {caller_account} (default region {session.region_name}).")
    refusal = account_mismatch(synthesized_accounts(manifest_path), caller_account)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    regions = stack_regions(manifest_path)
    actual: dict[str, str] = {}
    for stack_region in sorted({r or session.region_name for r in regions.values()}):
        in_region = deployed_stacks(
            boto3.Session(profile_name=args.profile, region_name=stack_region)
        )
        for name, stack_r in regions.items():
            if (stack_r or session.region_name) == stack_region and name in in_region:
                actual[name] = in_region[name]

    missing = [s for s in expected if s not in actual]
    unhealthy = [
        (s, actual[s]) for s in expected if s in actual and actual[s] not in _HEALTHY_STATES
    ]

    print(f"Completeness: {len(expected)} synthesized stack(s) checked.")
    if not missing and not unhealthy:
        print("OK: every synthesized stack exists and is in a COMPLETE state.")
        return 0

    if missing:
        print(
            f"\nFAIL: {len(missing)} synthesized stack(s) are NOT DEPLOYED AT ALL "
            "(a mid-deploy failure aborts the remaining stacks silently):",
            file=sys.stderr,
        )
        for name in missing:
            print(f"  - {name}", file=sys.stderr)

    if unhealthy:
        print(
            f"\nFAIL: {len(unhealthy)} stack(s) exist but are not healthy:",
            file=sys.stderr,
        )
        for name, status in unhealthy:
            hint = ""
            if status == "ROLLBACK_COMPLETE":
                hint = (
                    "  <- cannot be updated; delete it first: "
                    f"aws cloudformation delete-stack --stack-name {name}"
                )
            print(f"  - {name}: {status}{hint}", file=sys.stderr)

    print(
        "\nAn environment in this state can LOOK deployed while core features "
        "(login, tenant resolution) are broken. Re-run the deploy after "
        "addressing the failed stack.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
