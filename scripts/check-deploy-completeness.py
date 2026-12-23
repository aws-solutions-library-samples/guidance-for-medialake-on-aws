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

**Freshness (``--since``).** Presence and status alone pass a partial ``cdk deploy
--all`` on an account deployed before: the stacks the run never reached are still
there, still COMPLETE, from the previous deploy. With ``--since <ISO time>`` (the
deploy's start, which ``scripts/cdk-deploy-gated.sh`` passes) each expected stack must
also have been written by this deploy: its LastUpdatedTime (CreationTime for a stack
never updated) falls inside the window, or, because cdk deploys nothing for a stack
whose template is unchanged, its deployed template equals the synthesized one. A stack
that is neither is STALE and fails the gate. Without ``--since`` (a manual check run
outside a deploy) freshness is not checked.

RECOVERY NOTE, because it is documented nowhere else: a stack stuck in
``ROLLBACK_COMPLETE`` cannot be updated. It must be DELETED first
(``aws cloudformation delete-stack --stack-name <name>``) and then re-created by
the next deploy. ``UPDATE_ROLLBACK_COMPLETE`` on the other hand IS updatable.

Usage:
    scripts/check-deploy-completeness.py --profile <profile> [--manifest cdk.out/manifest.json]
    scripts/check-deploy-completeness.py --profile <profile> --prefix <prefix>-dev
    scripts/check-deploy-completeness.py --profile <profile> --since 2026-12-22T01:00:00+00:00
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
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

#: Clock skew allowed between the machine that started the deploy and CloudFormation's
#: timestamps. A stack written this close before ``--since`` still counts as fresh.
_CLOCK_SLACK = timedelta(minutes=2)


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


def stack_templates(manifest_path: Path) -> dict[str, Path]:
    """{stack_name: synthesized template file} from each artifact's ``templateFile``."""
    manifest = json.loads(manifest_path.read_text())
    out: dict[str, Path] = {}
    for artifact_id, artifact in manifest.get("artifacts", {}).items():
        if artifact.get("type") == "aws:cloudformation:stack":
            props = artifact.get("properties", {})
            template = props.get("templateFile")
            if template:
                out[props.get("stackName", artifact_id)] = manifest_path.parent / template
    return out


def deployed_stacks(session) -> dict[str, dict]:
    """{stack_name: DescribeStacks entry} for every stack in the account/region."""
    client = session.client("cloudformation")
    stacks: dict[str, dict] = {}
    paginator = client.get_paginator("describe_stacks")
    for page in paginator.paginate():
        for stack in page["Stacks"]:
            stacks[stack["StackName"]] = stack
    return stacks


def last_written(stack: dict) -> datetime | None:
    """When CloudFormation last wrote the stack: LastUpdatedTime, else CreationTime."""
    return stack.get("LastUpdatedTime") or stack.get("CreationTime")


def same_template(cfn_client, stack_name: str, template_path: Path) -> bool:
    """True when the deployed template equals the synthesized one (compared as JSON).

    ``cdk deploy`` skips a stack whose template has not changed, so such a stack keeps
    its old timestamp although it is current. Any read failure counts as not the same:
    the gate reports the stack rather than assuming it is current.
    """
    try:
        body = cfn_client.get_template(StackName=stack_name, TemplateStage="Original")[
            "TemplateBody"
        ]
        deployed = json.loads(body) if isinstance(body, str) else body
        synthesized = json.loads(template_path.read_text(encoding="utf-8"))
        return _ascii_only(deployed) == _ascii_only(synthesized)
    except Exception:  # noqa: BLE001 - any failure means "not proven current"
        return False


def _ascii_only(template: object) -> str:
    """The template as canonical JSON with every non-ASCII character as '?'.

    CloudFormation returns a stored template with each non-ASCII character (an
    em-dash in a description, say) replaced by '?', so both sides are reduced alike.
    """
    text = json.dumps(template, sort_keys=True, ensure_ascii=False)
    return "".join(c if ord(c) < 128 else "?" for c in text)


class Verdict:
    """The gate's findings. A plain class, not a dataclass: the tests load this script
    by path without registering it in sys.modules, which dataclasses require."""

    def __init__(self) -> None:
        self.missing: list[str] = []
        self.unhealthy: list[tuple[str, str]] = []
        #: (stack name, when last written) for COMPLETE stacks this deploy did not write.
        self.stale: list[tuple[str, datetime | None]] = []

    @property
    def ok(self) -> bool:
        return not (self.missing or self.unhealthy or self.stale)


def evaluate(
    expected: list[str],
    actual: dict[str, dict],
    since: datetime | None,
    is_same_template: Callable[[str], bool],
) -> Verdict:
    """Classify every expected stack as missing, unhealthy, stale or fine.

    ``since`` is the deploy's start; ``None`` skips the freshness check.
    ``is_same_template(name)`` is asked only for a healthy stack older than the window.
    """
    verdict = Verdict()
    for name in expected:
        stack = actual.get(name)
        if stack is None:
            verdict.missing.append(name)
            continue
        status = stack["StackStatus"]
        if status not in _HEALTHY_STATES:
            verdict.unhealthy.append((name, status))
            continue
        if since is None:
            continue
        written = last_written(stack)
        if written is not None and written >= since - _CLOCK_SLACK:
            continue
        if not is_same_template(name):
            verdict.stale.append((name, written))
    return verdict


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
    parser.add_argument(
        "--since",
        default=None,
        help="ISO-8601 start of this deploy; each stack must have been written after it "
        "(or still carry the synthesized template). Without it freshness is not checked.",
    )
    args = parser.parse_args()

    since: datetime | None = None
    if args.since:
        try:
            since = datetime.fromisoformat(args.since)
        except ValueError:
            print(f"FAIL: --since {args.since!r} is not an ISO-8601 time", file=sys.stderr)
            return 2
        if since.tzinfo is None:
            print("FAIL: --since needs a time zone (e.g. +00:00)", file=sys.stderr)
            return 2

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
    templates = stack_templates(manifest_path)
    actual: dict[str, dict] = {}
    sessions: dict[str, object] = {}
    for stack_region in sorted({r or session.region_name for r in regions.values()}):
        sessions[stack_region] = boto3.Session(profile_name=args.profile, region_name=stack_region)
        in_region = deployed_stacks(sessions[stack_region])
        for name, stack_r in regions.items():
            if (stack_r or session.region_name) == stack_region and name in in_region:
                actual[name] = in_region[name]

    def is_same_template(name: str) -> bool:
        template = templates.get(name)
        if template is None:
            return False
        stack_session = sessions[regions.get(name) or session.region_name]
        return same_template(stack_session.client("cloudformation"), name, template)

    verdict = evaluate(expected, actual, since, is_same_template)
    missing, unhealthy, stale = verdict.missing, verdict.unhealthy, verdict.stale

    print(f"Completeness: {len(expected)} synthesized stack(s) checked.")
    if since is not None:
        print(f"Freshness: each stack must have been written since {since.isoformat()}.")
    if verdict.ok:
        print("OK: every synthesized stack exists and is in a COMPLETE state.")
        return 0

    if stale:
        print(
            f"\nFAIL: {len(stale)} stack(s) are COMPLETE but were NOT written by this deploy "
            "(left over from an earlier deploy; the run never reached them):",
            file=sys.stderr,
        )
        for name, written in stale:
            when = written.isoformat() if written else "unknown"
            print(f"  - {name}: last written {when}", file=sys.stderr)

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
