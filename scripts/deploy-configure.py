#!/usr/bin/env python3
"""Interactive wizard that generates infra/deploy-config.yaml.

Walks a first-time deployer through Media Lake environment setup:

  1. Preflight   - AWS CLI, credentials, and CDK bootstrap checks (warn-only)
  2. Environments - name, region, Neptune sizing profile, and initial admin
                   user for each environment
  3. Advanced    - optional S3 config bucket, enterprise federation guidance,
                   CLI credentials, and deploying into an existing VPC
  4. Write       - validates against the same Pydantic schema CDK uses
                   (infra/config/models/yaml_models.py) before writing

Usage (normally via the Makefile):

    make deploy-configure [PROFILE=<aws-profile>]
    # or directly:
    infra/.venv/bin/python scripts/deploy-configure.py [--profile <aws-profile>]

The wizard never deploys or modifies AWS resources; it only writes
infra/deploy-config.yaml (backing up any existing file first).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"
CONFIG_PATH = INFRA_DIR / "deploy-config.yaml"
BASE_CONFIG_PATH = INFRA_DIR / "base-config.json"

# Resource naming prefix: 2-10 lowercase alphanumeric, starting with a letter.
# Mirrors RESOURCE_PREFIX_PATTERN in infra/config/models/yaml_models.py.
RESOURCE_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{1,9}$")

# Regions the wizard offers: the VALIDATED set from the region capability table
# (infra/constants/_regions.py), which is also what the deploy-config schema and
# per-feature availability read. Deliberately narrower than Regions.DEPLOYABLE:
# a region joins VALIDATED once a full deployment has been verified end to end.
sys.path.insert(0, str(INFRA_DIR))
from constants._regions import Regions  # noqa: E402

_REGION_LABELS = {
    "us-east-1": "US East (N. Virginia)",
    "eu-west-1": "Europe (Ireland)",
}
SUPPORTED_REGIONS: list[tuple[str, str]] = [
    (region, _REGION_LABELS.get(region, region)) for region in Regions.VALIDATED
]

# Neptune sizing profiles the wizard offers. 'custom' is left to hand-editing because
# it needs every sizing field; the values shown come from the same profile table the
# deploy-config schema resolves against.
from constants._services.neptune import NeptuneServerlessProfiles  # noqa: E402


def _profile_label(name: str) -> str:
    sizing = NeptuneServerlessProfiles.BY_NAME[name]
    count = sizing.reader_count
    readers = (
        "no reader" if count == 0 else f"{count} reader" + ("s" if count > 1 else "")
    )
    return f"{sizing.min_capacity_ncu:g}-{sizing.max_capacity_ncu:g} NCU, {readers}"


NEPTUNE_PROFILES: list[tuple[str, str]] = [
    (name, _profile_label(name))
    for name in (NeptuneServerlessProfiles.DEV, NeptuneServerlessProfiles.PRODUCTION)
]

# ANSI colors (match scripts/ conventions: RED/GREEN/YELLOW/NC + check/cross)
GREEN = "\033[0;32m"
YELLOW = "\033[0;33m"
RED = "\033[0;31m"
CYAN = "\033[0;36m"
BOLD = "\033[1m"
DIM = "\033[2m"
NC = "\033[0m"

FEDERATION_GUIDANCE = """\
      # Enterprise federation (optional) -- register SAML/OIDC identity
      # providers on the shared Cognito user pool at deploy time. Each IdP
      # declares the tenant its just-in-time (JIT) users join. OIDC client
      # secrets are referenced from SSM / Secrets Manager, NEVER inline.
      # See infra/deploy-config.example.yaml for full field documentation.
      #
      # federation:
      #   idps:
      #     - idp_id: okta-corp            # Cognito provider name (alnum + hyphen)
      #       type: SAML                   # SAML or OIDC
      #       tenant_id: acme              # tenant JIT users of this IdP join
      #       metadata_url: https://acme.okta.com/app/xxxx/sso/saml/metadata
      #       attribute_mapping:
      #         email: email
      #         custom:idp_groups: groups  # required for group_mapping to work
      #       group_mapping:
      #         Engineering: engineering-team
      #       default_teams:
      #         - Viewers
      #       jit_provisioning: true
"""


def info(msg: str) -> None:
    print(f"{GREEN}\u2713{NC} {msg}")


def warn(msg: str) -> None:
    print(f"{YELLOW}\u26a0{NC} {msg}")


def fail(msg: str) -> None:
    print(f"{RED}\u274c{NC} {msg}")


def heading(title: str, subtitle: str = "") -> None:
    print()
    print(f"{BOLD}{CYAN}{'=' * 64}{NC}")
    print(f"{BOLD}{CYAN}  {title}{NC}")
    if subtitle:
        print(f"{DIM}  {subtitle}{NC}")
    print(f"{BOLD}{CYAN}{'=' * 64}{NC}")


def explain(*lines: str) -> None:
    """Print an indented explanation block before a prompt."""
    print()
    for line in lines:
        print(f"  {DIM}{line}{NC}")


def ask(prompt: str, default: str | None = None) -> str:
    """Prompt for a value; returns the default (may be empty) on blank input."""
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{BOLD}> {prompt}{suffix}: {NC}").strip()
    except EOFError:
        # Non-interactive input exhausted -- treat as accepting the default.
        raw = ""
        print()
    if not raw and default is not None:
        return default
    return raw


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = ask(f"{prompt} ({hint})", default="y" if default else "n").lower()
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        warn("Please answer 'y' or 'n'.")


def ask_menu(
    prompt: str, options: list[tuple[str, str]], default_index: int = 0
) -> str:
    """Numbered selection menu. Returns the chosen option value.

    With a single option it still renders the menu (so users see what is and
    isn't available) but accepts Enter to select it.
    """
    print()
    print(f"{BOLD}  {prompt}{NC}")
    for i, (value, description) in enumerate(options, start=1):
        marker = f"{GREEN}*{NC}" if (i - 1) == default_index else " "
        print(f"   {marker} {i}) {value:<16} {DIM}{description}{NC}")
    while True:
        raw = ask("Select option", default=str(default_index + 1))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        warn(f"Enter a number between 1 and {len(options)}.")


def run_aws(args: list[str], profile: str | None) -> tuple[int, str]:
    """Run an AWS CLI command; returns (exit_code, stdout)."""
    cmd = ["aws", *args, "--output", "json", "--no-cli-pager"]
    if profile:
        cmd += ["--profile", profile]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    return proc.returncode, proc.stdout


# ---------------------------------------------------------------------------
# Preflight checks (warn-only; the wizard never blocks on AWS state)
# ---------------------------------------------------------------------------


def preflight(profile: str | None) -> tuple[str | None, set[str]]:
    """Check the AWS CLI, credentials and CDK bootstrap.

    Returns the account ID (None when unknown) and the regions found unbootstrapped,
    so the closing next-steps can print exact `cdk bootstrap` commands.
    """
    heading(
        "Step 1/4 - Preflight checks",
        "Verifying your AWS setup. Warnings here don't block the wizard.",
    )
    explain(
        "Media Lake deploys with the AWS CDK using your current AWS",
        "credentials. The AWS *account* is never stored in deploy-config.yaml;",
        "it always comes from the credentials you deploy with.",
    )

    if shutil.which("aws") is None:
        warn("AWS CLI not found. Install AWS CLI v2 before deploying.")
        return None, set()
    info("AWS CLI found")

    profile_note = f" (profile: {profile})" if profile else " (default credentials)"
    code, out = run_aws(["sts", "get-caller-identity"], profile)
    if code != 0:
        warn(f"Could not resolve AWS credentials{profile_note}.")
        warn("Run 'aws configure' or 'aws sso login' before deploying.")
        return None, set()

    identity = json.loads(out)
    account = identity.get("Account", "unknown")
    info(f"AWS credentials OK{profile_note} - account {BOLD}{account}{NC}")

    # CDK bootstrap check: the CDKToolkit stack must exist in each target
    # region before the first deploy -- AND in us-east-1 whatever the target,
    # because every environment's CloudFront WAF/certificate EdgeStack deploys
    # there. Warn-only; region prompts come later, so check the offered regions.
    unbootstrapped: set[str] = set()
    for region, _ in SUPPORTED_REGIONS:
        code, _ = run_aws(
            [
                "cloudformation",
                "describe-stacks",
                "--stack-name",
                "CDKToolkit",
                "--region",
                region,
            ],
            profile,
        )
        if code == 0:
            info(f"CDK is bootstrapped in {region}")
        else:
            unbootstrapped.add(region)
            warn(f"CDK does not appear to be bootstrapped in {region}.")
            bootstrap_cmd = f"cdk bootstrap aws://{account}/{region}"
            if profile:
                bootstrap_cmd += f" --profile {profile}"
            warn(f"Before your first deploy, run: {BOLD}{bootstrap_cmd}{NC}")
    return account, unbootstrapped


# ---------------------------------------------------------------------------
# Environment collection
# ---------------------------------------------------------------------------


def default_resource_prefix() -> str:
    """Suggest the resource prefix from base-config.json (fallback: ml2)."""
    try:
        return json.loads(BASE_CONFIG_PATH.read_text())["deployment"]["resource_prefix"]
    except (OSError, KeyError, ValueError):
        return "ml2"


def ask_resource_prefix() -> str:
    explain(
        "The resource prefix is the first token of every AWS resource name:",
        "stacks, Lambdas, tables, SSM paths all follow",
        "{prefix}-{environment}-{name} (e.g. acme-dev-lambda-assets-api).",
        "Use 2-10 lowercase letters/digits, starting with a letter. Pick a",
        "unique prefix per Media Lake instance if you deploy several into",
        "the same AWS account (e.g. ml2, mldam, acmedam).",
    )
    while True:
        prefix = ask("Resource prefix", default=default_resource_prefix())
        if RESOURCE_PREFIX_RE.fullmatch(prefix):
            return prefix
        warn(
            f"'{prefix}' is invalid: 2-10 lowercase alphanumeric characters, "
            "starting with a letter (e.g. ml2, mlake)."
        )


def ask_environment_name(taken: set[str]) -> str:
    explain(
        "Environment names become part of every AWS resource name",
        "(e.g. acme-dev-AssetServiceStack, acme-dev-lambda-assets-api), so they",
        "must be 1-4 lowercase letters. Examples: dev, stg, prod, qa, uat.",
    )
    while True:
        name = ask("Environment name", default="dev" if "dev" not in taken else None)
        if not name:
            warn("Environment name is required.")
            continue
        if not re.fullmatch(r"[a-z]{1,4}", name):
            warn(
                f"'{name}' is invalid: use 1-4 lowercase letters only "
                "(e.g. dev, stg, prod, qa)."
            )
            continue
        if name in taken:
            warn(f"Environment '{name}' is already defined in this run.")
            continue
        return name


TAG_PAIR_RE = re.compile(r"^[\w\s+=.:/@-]{1,128}$")
RESERVED_TAG_KEYS = {"media_lake_resource_prefix", "media_lake_env"}


def parse_tags(raw: str) -> dict[str, str]:
    """Parse ``key=value, key2=value2`` into a dict; raises ValueError on a bad pair."""
    tags: dict[str, str] = {}
    for pair in filter(None, (part.strip() for part in raw.split(","))):
        key, sep, value = pair.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            raise ValueError(f"'{pair}' is not key=value")
        if key.lower().startswith("aws:") or key in RESERVED_TAG_KEYS:
            raise ValueError(f"'{key}' is reserved")
        if not TAG_PAIR_RE.match(key) or (value and not TAG_PAIR_RE.match(value)):
            raise ValueError(f"'{pair}' has characters AWS does not allow in tags")
        tags[key] = value
    return tags


def ask_tags(name: str) -> dict[str, str]:
    while True:
        raw = ask(
            f"Resource tags for '{name}' (key=value, comma-separated)", default=""
        )
        try:
            return parse_tags(raw)
        except ValueError as exc:
            warn(f"{exc}. Example: cost_center=1234, owner=media-team")


def ask_email() -> str:
    while True:
        email = ask("Admin email address")
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s.]+(\.[^@\s.]+)*", email or ""):
            return email
        warn("Enter a valid email address (e.g. admin@example.com).")


def collect_environment(taken: set[str], global_prefix: str) -> tuple[str, dict]:
    name = ask_environment_name(taken)

    explain(
        "Each environment deploys to one AWS region. Its CloudFront WAF and",
        f"certificate always deploy to {Regions.EDGE} (an AWS requirement), in",
        "a small <prefix>-<env>-EdgeStack, whatever region you pick here.",
    )
    region = ask_menu(f"AWS region for '{name}'", SUPPORTED_REGIONS)

    explain(
        "The entity graph runs on Neptune Serverless. 'dev' is a single",
        "writer in one AZ that scales 1-8 NCU; 'production' adds a reader in",
        "a second AZ, scales 2.5-64 NCU, and turns on deletion protection.",
        "For custom sizing, edit the neptune: block afterwards (see",
        "infra/deploy-config.example.yaml).",
    )
    neptune_profile = ask_menu(
        f"Neptune sizing profile for '{name}'",
        NEPTUNE_PROFILES,
        default_index=1 if name.startswith("prod") else 0,
    )

    explain(
        f"Resources in '{name}' will be named {global_prefix}-{name}-... by",
        "default. You can override the prefix for this environment only,",
        "e.g. to keep two instances of the same environment apart in one",
        "account. Press Enter to keep the global prefix.",
    )
    env_prefix: str | None = None
    while True:
        raw = ask(f"Resource prefix override for '{name}'", default="")
        if not raw or raw == global_prefix:
            break
        if RESOURCE_PREFIX_RE.fullmatch(raw):
            env_prefix = raw
            break
        warn(
            f"'{raw}' is invalid: 2-10 lowercase alphanumeric characters, "
            "starting with a letter (e.g. ml2, mlake)."
        )

    explain(
        f"Every resource in '{name}' is tagged media_lake_resource_prefix and",
        "media_lake_env. Add your own tags (cost center, owner, purpose) here,",
        "or press Enter and add a tags: block to deploy-config.yaml later.",
    )
    tags = ask_tags(name)

    explain(
        "Media Lake creates one initial administrator in the Cognito user",
        "pool during deployment. This user receives an email invitation with",
        "a temporary password, and is used for the first sign-in to invite",
        "everyone else. Use a real mailbox you can access.",
    )
    first_name = ""
    while not first_name:
        first_name = ask("Admin first name")
        if not first_name:
            warn("First name is required.")
    last_name = ""
    while not last_name:
        last_name = ask("Admin last name")
        if not last_name:
            warn("Last name is required.")
    email = ask_email()

    env_config = {
        "aws_region": region,
        "cognito": {
            "initial_user": {
                "first_name": first_name,
                "last_name": last_name,
                "email": email,
            }
        },
    }
    if env_prefix:
        env_config["resource_prefix"] = env_prefix
    env_config["neptune"] = {"profile": neptune_profile}
    if tags:
        env_config["tags"] = tags
    prefix_note = f", prefix {env_prefix}" if env_prefix else ""
    info(f"Environment '{name}' configured: {region}, admin {email}{prefix_note}")
    return name, env_config


# ---------------------------------------------------------------------------
# Advanced networking: deploy into an existing VPC
# (existing-VPC design)
# ---------------------------------------------------------------------------

VPC_ID_RE = re.compile(r"^vpc-[0-9a-f]{8,17}$")
SUBNET_ID_RE = re.compile(r"^subnet-[0-9a-f]{8,17}$")
#: Endpoint config keys and labels, in network_models.ENDPOINT_SERVICES order.
ENDPOINT_LABELS: list[tuple[str, str]] = [
    ("s3", "S3 (gateway)"),
    ("dynamodb", "DynamoDB (gateway)"),
    ("secrets_manager", "Secrets Manager (interface)"),
    ("eventbridge", "EventBridge (interface)"),
    ("eventbridge_v2", "EventBridge V2 (interface)"),
]


def _discovery():
    """scripts/network-discover.py as a module (its file name has a hyphen)."""
    path = Path(__file__).resolve().parent / "network-discover.py"
    spec = importlib.util.spec_from_file_location("network_discover", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["network_discover"] = module
    spec.loader.exec_module(module)
    return module


def ask_numbers(prompt: str, count: int, default: list[int]) -> list[int]:
    """Comma-separated 1-based choices from a numbered list."""
    default_text = ",".join(str(i) for i in default)
    while True:
        raw = ask(prompt, default=default_text)
        try:
            picks = [int(x) for x in raw.replace(" ", "").split(",") if x]
        except ValueError:
            picks = []
        if (
            picks
            and all(1 <= p <= count for p in picks)
            and len(set(picks)) == len(picks)
        ):
            return picks
        warn(f"Enter distinct numbers between 1 and {count}, separated by commas.")


def _ask_ids(prompt: str, pattern: re.Pattern[str], low: int, high: int) -> list[str]:
    while True:
        raw = ask(prompt)
        ids = [x.strip() for x in raw.split(",") if x.strip()]
        if low == 0 and not ids:
            return []
        valid = all(pattern.fullmatch(i) for i in ids) and len(set(ids)) == len(ids)
        if low <= len(ids) <= high and valid:
            return ids
        warn(
            f"Enter {low}-{high} distinct ids, comma-separated (e.g. subnet-0abc1234def567890)."
        )


def ask_endpoints(clashes: set[str]) -> object:
    """``true``, ``false`` or a per-service map for network.endpoints."""
    if clashes:
        names = ", ".join(label for key, label in ENDPOINT_LABELS if key in clashes)
        warn(f"The VPC already has endpoints Media Lake would clash with: {names}.")
    choice = ask_menu(
        "VPC endpoints Media Lake creates",
        [
            (
                "all",
                "the standard set: S3, DynamoDB, Secrets Manager, EventBridge, EventBridge V2",
            ),
            ("none", "none: the VPC provides them, or the traffic uses egress"),
            ("custom", "choose per service"),
        ],
        default_index=2 if clashes else 0,
    )
    if choice == "all":
        return True
    if choice == "none":
        return False
    return {
        key: ask_yes_no(f"Create the {label} endpoint", default=key not in clashes)
        for key, label in ENDPOINT_LABELS
    }


def ask_models_in_private_subnets() -> bool:
    """``models_use_private_subnets``: asked only when no own model subnets are used."""
    explain(
        "If the VPC has no room for model subnets, runtime models can run in the",
        "private subnets instead (each must be /26 or larger). They then have no",
        "isolated route table and no restricted S3 endpoint; the model security",
        "group still limits them to HTTPS to S3.",
    )
    return ask_yes_no("Run runtime models in the private subnets", default=False)


def collect_network_typed() -> dict:
    """Existing-VPC ids typed by hand, when the AWS CLI cannot list them."""
    explain(
        "Type the ids instead. Find them with 'make network-discover' or the VPC",
        "console, and check them afterwards with 'make validate-config'.",
    )
    while True:
        vpc_id = ask("Existing VPC id")
        if VPC_ID_RE.fullmatch(vpc_id):
            break
        warn("A VPC id looks like vpc-0abc1234def567890.")
    private = _ask_ids(
        "Private subnet ids (2 or 3, different AZs, with internet egress)",
        SUBNET_ID_RE,
        2,
        3,
    )
    model: list[str] = []
    if ask_yes_no("Use your own isolated subnets for runtime models", default=False):
        model = _ask_ids(
            f"Model subnet ids ({len(private)}, one per private-subnet AZ)",
            SUBNET_ID_RE,
            len(private),
            len(private),
        )
    existing: dict = {"vpc_id": vpc_id, "private_subnet_ids": private}
    if model:
        existing["model_subnet_ids"] = model
    elif ask_models_in_private_subnets():
        existing["models_use_private_subnets"] = True
    network: dict = {"existing_vpc": existing, "endpoints": ask_endpoints(set())}
    network["flow_logs"] = ask_yes_no("Add a VPC flow log to this VPC", default=False)
    return network


def collect_network(name: str, region: str, profile: str | None) -> dict:
    """The ``network`` block for one environment, picked from the account's VPCs."""
    explain(
        f"'{name}' will deploy into a VPC you already have instead of creating one.",
        "You need 2 or 3 private subnets in different availability zones, each with",
        "internet egress (NAT gateway, Transit Gateway or firewall). Runtime models",
        "use isolated subnets: yours, or ones Media Lake creates in the VPC.",
    )
    try:
        discover = _discovery()
        aws = discover.AwsCli(profile=profile, region=region)
        vpcs = discover.list_vpcs(aws)
    except Exception as exc:  # noqa: BLE001 - any AWS failure falls back to typing
        warn(f"Could not list VPCs in {region} ({exc}).")
        return collect_network_typed()
    if not vpcs:
        warn(f"No VPCs found in {region}.")
        return collect_network_typed()

    options = [
        (
            v["vpc_id"],
            f"{v['name'] or '(no name)'}  {','.join(v['cidrs'])}  {v['subnets']} subnets"
            + ("  default VPC" if v["default"] else ""),
        )
        for v in vpcs
    ]
    vpc_id = ask_menu(f"VPC for '{name}' in {region}", options)
    try:
        facts = discover.checks.collect(aws.ec2_call(region), vpc_id)
        rows = discover.classify(facts)
        suggestion = discover.suggest(region, vpc_id, facts, rows)
    except Exception as exc:  # noqa: BLE001
        warn(f"Could not read {vpc_id} ({exc}).")
        return collect_network_typed()

    private_rows = [r for r in rows if r["kind"] == "private" and r["ipv4"]]
    if len(private_rows) < 2:
        warn(
            f"{vpc_id} has {len(private_rows)} private subnet(s) with internet egress; "
            "Media Lake needs 2 or 3 in different AZs."
        )
        return collect_network_typed()
    print()
    print(f"{BOLD}  Private subnets in {vpc_id}{NC}")
    for i, r in enumerate(private_rows, start=1):
        verdict = {"pass": "egress ok", "warn": "egress unconfirmed"}.get(
            r["egress"], "NO EGRESS"
        )
        print(
            f"    {i}) {r['subnet_id']:<26} {r['az']:<12} {r['cidr']:<18} "
            f"{DIM}{verdict}; {r['name']}{NC}"
        )
    suggested = (
        suggestion.get("network", {})
        .get("existing_vpc", {})
        .get("private_subnet_ids", [])
    )
    default = [
        i for i, r in enumerate(private_rows, start=1) if r["subnet_id"] in suggested
    ] or [
        1,
        2,
    ]
    while True:
        picks = ask_numbers(
            "Private subnets (2 or 3, comma-separated)", len(private_rows), default
        )
        chosen = [private_rows[p - 1] for p in picks]
        azs = [r["az"] for r in chosen]
        if not 2 <= len(chosen) <= 3:
            warn("Pick 2 or 3 subnets.")
        elif len(set(azs)) != len(azs):
            warn("Each subnet must be in a different availability zone.")
        elif any(r["egress"] == "fail" for r in chosen):
            warn("One of those subnets has no working internet egress.")
        else:
            break
    private_ids = [r["subnet_id"] for r in chosen]

    model_ids: list[str] = []
    isolated = [
        r for r in rows if r["kind"] == "isolated" and r["ipv4"] and r["az"] in azs
    ]
    explain(
        "Runtime models run in isolated subnets: no internet route, and a route",
        "table of their own. Media Lake creates one per AZ (a free /24 from the",
        "VPC's address range) unless you have suitable subnets already.",
    )
    if isolated and ask_yes_no(
        "Use your own isolated subnets for runtime models", default=False
    ):
        print()
        print(f"{BOLD}  Isolated subnets in {', '.join(azs)}{NC}")
        for i, r in enumerate(isolated, start=1):
            print(
                f"    {i}) {r['subnet_id']:<26} {r['az']:<12} {r['cidr']:<18} {DIM}{r['name']}{NC}"
            )
        while True:
            picks = ask_numbers(
                f"Model subnets ({len(azs)}, one per AZ)",
                len(isolated),
                list(range(1, len(azs) + 1)),
            )
            picked = [isolated[p - 1] for p in picks]
            if sorted(r["az"] for r in picked) == sorted(azs):
                model_ids = [
                    next(r["subnet_id"] for r in picked if r["az"] == az) for az in azs
                ]
                break
            warn(f"Pick exactly one subnet in each of {', '.join(azs)}.")
    shared = not model_ids and ask_models_in_private_subnets()

    report = discover.checks.evaluate(
        discover.checks.NetworkInputs(
            region=region,
            vpc_id=vpc_id,
            private_subnet_ids=private_ids,
            model_subnet_ids=model_ids,
            models_use_private_subnets=shared,
            endpoints=[key for key, _ in ENDPOINT_LABELS],
        ),
        facts,
    )
    clashes = {f.subject for f in report.failed if f.check == "endpoint"}
    for finding in report.failed:
        if finding.check != "endpoint":
            warn(f"{finding.subject}: {finding.message}")

    existing: dict = {"vpc_id": vpc_id, "private_subnet_ids": private_ids}
    if model_ids:
        existing["model_subnet_ids"] = model_ids
    elif shared:
        existing["models_use_private_subnets"] = True
    network: dict = {"existing_vpc": existing, "endpoints": ask_endpoints(clashes)}
    explain(
        "Media Lake can add a VPC flow log to this VPC. Most teams already have",
        "their own, so the default is no.",
    )
    network["flow_logs"] = ask_yes_no("Add a VPC flow log to this VPC", default=False)
    return network


def render_network(network: dict) -> list[str]:
    """The network block, indented under an environment."""
    existing = network["existing_vpc"]
    lines = [
        "    # Deploy into an existing VPC (see infra/deploy-config.example.yaml).",
        "    # Check it against the account with: make validate-config",
        "    network:",
        "      existing_vpc:",
        f"        vpc_id: {existing['vpc_id']}",
        "        private_subnet_ids: ["
        + ", ".join(existing["private_subnet_ids"])
        + "]",
    ]
    if existing.get("model_subnet_ids"):
        lines.append(
            "        model_subnet_ids: ["
            + ", ".join(existing["model_subnet_ids"])
            + "]"
        )
    elif existing.get("models_use_private_subnets"):
        lines.append(
            "        # Runtime models run in the private subnets (no isolated model subnets)"
        )
        lines.append("        models_use_private_subnets: true")
    else:
        lines.append(
            "        # model_subnet_ids omitted: Media Lake creates isolated model subnets"
        )
    endpoints = network.get("endpoints", True)
    if isinstance(endpoints, dict):
        lines.append("      endpoints:")
        lines += [
            f"        {key}: {'true' if value else 'false'}"
            for key, value in endpoints.items()
        ]
    else:
        lines.append(f"      endpoints: {'true' if endpoints else 'false'}")
    lines.append(f"      flow_logs: {'true' if network.get('flow_logs') else 'false'}")
    return lines


# ---------------------------------------------------------------------------
# YAML generation
# ---------------------------------------------------------------------------


def yaml_quote(value: str) -> str:
    """Quote a YAML scalar defensively (handles ':', '#', quotes, etc.)."""
    return json.dumps(value)


def render_yaml(
    environments: dict[str, dict],
    resource_prefix: str,
    config_bucket: str | None,
    federation_envs: set[str],
    use_cli_credentials: bool = False,
) -> str:
    """Render deploy-config.yaml by hand so we control comments and layout.

    The output is validated with the real Pydantic schema before writing, so
    hand-rendering can't drift from what CDK accepts.
    """
    lines: list[str] = [
        "# Media Lake Deployment Configuration",
        f"# Generated by scripts/deploy-configure.py on {datetime.now():%Y-%m-%d %H:%M:%S}",
        "# Re-run 'make deploy-configure' to regenerate, or edit by hand.",
        "# This file is git-ignored; see infra/deploy-config.example.yaml for docs.",
        "#",
        "# Deploy with:  cdk deploy --all -c environment=<env> [--profile <aws-profile>]",
        "#         or:   make deploy PROFILE=<aws-profile>",
        "",
    ]
    if config_bucket:
        lines += [
            "# S3 mode: per-environment configs are loaded from this bucket",
            "# instead of infra/config/environments/.",
            f"config_bucket: {yaml_quote(config_bucket)}",
            "",
        ]
    lines += [
        "# Global resource naming prefix: every resource is named",
        "# {prefix}-{environment}-{name}. Overrides base-config.json;",
        "# a per-environment resource_prefix below overrides this.",
        f"resource_prefix: {resource_prefix}",
        "",
    ]
    if use_cli_credentials:
        lines += [
            "# Deploy with the caller's own credentials instead of the CDK bootstrap",
            "# roles. The account still needs `cdk bootstrap`, and the deploying",
            "# identity needs permission to create every resource.",
            "deployment_options:",
            "  use_cli_credentials: true",
            "",
        ]
    lines.append("environments:")
    for name, env in environments.items():
        user = env["cognito"]["initial_user"]
        lines += [
            f"  {name}:",
            f"    aws_region: {env['aws_region']}",
        ]
        if env.get("resource_prefix"):
            lines += [
                "    # Per-environment override of the global resource_prefix.",
                f"    resource_prefix: {env['resource_prefix']}",
            ]
        neptune = env.get("neptune")
        if neptune:
            lines += [
                "    # Neptune Serverless sizing: dev | production | custom, plus",
                "    # optional overrides (see infra/deploy-config.example.yaml).",
                "    neptune:",
                f"      profile: {neptune['profile']}",
            ]
        tags = env.get("tags")
        lines += [
            "    # Resource tags applied to every stack and runtime-provisioned",
            "    # resource, on top of media_lake_resource_prefix / media_lake_env.",
        ]
        if tags:
            lines.append("    tags:")
            lines += [
                f"      {yaml_quote(k)}: {yaml_quote(v)}" for k, v in tags.items()
            ]
        else:
            lines += ["    # tags:", '    #   cost_center: "1234"']
        lines += [
            "    cognito:",
            "      # Initial administrator - created in Cognito on first deploy,",
            "      # receives an email invitation with a temporary password.",
            "      initial_user:",
            f"        first_name: {yaml_quote(user['first_name'])}",
            f"        last_name: {yaml_quote(user['last_name'])}",
            f"        email: {yaml_quote(user['email'])}",
        ]
        if name in federation_envs:
            lines.append(FEDERATION_GUIDANCE.rstrip("\n"))
        if env.get("network"):
            lines += render_network(env["network"])
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def validate_config(yaml_text: str) -> bool:
    """Validate the rendered YAML with the same Pydantic models CDK uses.

    Returns True if validated, False if validation had to be skipped because
    dependencies are unavailable (raises SystemExit on actual invalidity).
    """
    try:
        import yaml as pyyaml
    except ImportError:
        warn("PyYAML not available in this interpreter - skipping validation.")
        warn("Install the CDK app's dependencies to validate: pip install -r infra/requirements.txt")
        return False

    data = pyyaml.safe_load(yaml_text)

    sys.path.insert(0, str(INFRA_DIR))
    try:
        from config.models.yaml_models import DeploymentConfigYAML
    except ImportError:
        warn("infra config models unavailable - skipping schema validation.")
        return False

    try:
        DeploymentConfigYAML.model_validate(data)
    except Exception as exc:  # pydantic.ValidationError
        fail("Generated configuration failed schema validation:")
        print(f"{RED}{exc}{NC}")
        fail("This is a wizard bug - nothing was written. Please report it.")
        raise SystemExit(1) from exc
    return True


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate infra/deploy-config.yaml interactively"
    )
    parser.add_argument(
        "--profile", default=None, help="AWS profile for preflight checks"
    )
    args = parser.parse_args()

    heading("Media Lake - Deployment Configuration Wizard")
    print()
    print("  This wizard creates infra/deploy-config.yaml, the file that")
    print("  defines which environments (dev, prod, ...) Media Lake deploys,")
    print("  their AWS regions, the resource naming prefix, and each")
    print("  environment's initial admin user.")
    print(f"  {DIM}Press Enter to accept [defaults]. Ctrl+C exits without writing.{NC}")

    # Existing file handling: never clobber silently.
    if CONFIG_PATH.exists():
        explain(
            f"{CONFIG_PATH.relative_to(REPO_ROOT)} already exists.",
            "The wizard will back it up with a timestamp before writing.",
        )
        if not ask_yes_no("Replace the existing deploy-config.yaml", default=False):
            info("Keeping the existing file. Nothing was changed.")
            return 0

    account, unbootstrapped = preflight(args.profile)

    heading(
        "Step 2/4 - Environments",
        "Define one or more deployment environments (most start with just 'dev').",
    )
    resource_prefix = ask_resource_prefix()
    environments: dict[str, dict] = {}
    while True:
        name, env = collect_environment(set(environments), resource_prefix)
        environments[name] = env
        explain(
            "You can define additional environments (e.g. stg, prod) now, or",
            "re-run this wizard later to add them. Each environment is a full,",
            "independent Media Lake deployment (~28 CloudFormation stacks).",
        )
        if not ask_yes_no("Add another environment", default=False):
            break

    heading(
        "Step 3/4 - Advanced options",
        "Optional settings - the defaults are right for most deployments.",
    )
    explain(
        "S3 config mode: by default, per-environment infrastructure configs",
        "are read from infra/config/environments/ in this repo (local mode).",
        "Teams that manage config centrally can load them from an S3 bucket",
        "instead. If unsure, say no.",
    )
    config_bucket: str | None = None
    if ask_yes_no(
        "Load environment configs from an S3 bucket (S3 mode)", default=False
    ):
        while True:
            bucket = ask("S3 bucket name").lower()
            if (
                3 <= len(bucket) <= 63
                and all(c.isalnum() or c == "-" for c in bucket)
                and not bucket.startswith("-")
                and not bucket.endswith("-")
            ):
                config_bucket = bucket
                break
            warn("Bucket names are 3-63 chars: lowercase letters, digits, hyphens.")

    explain(
        "Enterprise federation: connect corporate identity providers (Okta,",
        "Azure AD / Entra, ...) via SAML or OIDC so employees sign in with",
        "SSO. Setup needs values from your IdP admin (metadata URL, client",
        "IDs, secrets in SSM), so the wizard writes a documented template",
        "into the file for you to fill in later rather than prompting now.",
    )
    federation_envs: set[str] = set()
    if ask_yes_no("Include a federation (SSO) template in the config", default=False):
        federation_envs = set(environments)

    explain(
        "CLI credentials: by default the CDK deploys through the roles that",
        "`cdk bootstrap` creates (cdk-hnb659fds-*). Some organizations block",
        "those roles; then deploy with your own credentials instead. Your",
        "identity must be allowed to create every Media Lake resource. If",
        "unsure, say no.",
    )
    use_cli_credentials = ask_yes_no(
        "Deploy with your own credentials instead of the CDK bootstrap roles",
        default=False,
    )

    explain(
        "Advanced networking: by default Media Lake creates its own VPC with",
        "NAT gateways and VPC endpoints. Choose this to deploy into a VPC and",
        "subnets you already have instead. If unsure, say no.",
    )
    if ask_yes_no(
        "Configure advanced networking (deploy into an existing VPC)", default=False
    ):
        for name, env in environments.items():
            if len(environments) > 1 and not ask_yes_no(
                f"Use an existing VPC for '{name}'", default=True
            ):
                continue
            env["network"] = collect_network(name, env["aws_region"], args.profile)

    heading("Step 4/4 - Review and write")
    yaml_text = render_yaml(
        environments, resource_prefix, config_bucket, federation_envs, use_cli_credentials
    )
    print()
    print(f"{DIM}{'-' * 64}{NC}")
    print(yaml_text, end="")
    print(f"{DIM}{'-' * 64}{NC}")

    if not ask_yes_no(
        f"Write this to {CONFIG_PATH.relative_to(REPO_ROOT)}", default=True
    ):
        info("Aborted. Nothing was written.")
        return 0

    if validate_config(yaml_text):
        info("Configuration validated against the CDK deployment schema")
    network_envs = [n for n, e in environments.items() if e.get("network")]

    if CONFIG_PATH.exists():
        backup = CONFIG_PATH.with_name(
            f"deploy-config.yaml.bak.{datetime.now():%Y%m%d-%H%M%S}"
        )
        shutil.copy2(CONFIG_PATH, backup)
        info(f"Existing file backed up to {backup.relative_to(REPO_ROOT)}")

    CONFIG_PATH.write_text(yaml_text)
    info(f"Wrote {CONFIG_PATH.relative_to(REPO_ROOT)}")

    print()
    print(f"{BOLD}Next steps:{NC}")
    step = 1
    print(f"  {step}. Review the generated file: {CONFIG_PATH.relative_to(REPO_ROOT)}")
    step += 1
    if federation_envs:
        print(
            f"  {step}. Fill in the commented federation template (or leave it commented)"
        )
        step += 1
    profile_flag = f" --profile {args.profile}" if args.profile else ""
    needed = {env["aws_region"] for env in environments.values()} | {"us-east-1"}
    to_bootstrap = sorted(needed & unbootstrapped)
    if to_bootstrap:
        print(f"  {step}. Bootstrap CDK (once per account and region):")
        for region in to_bootstrap:
            print(f"       cdk bootstrap aws://{account or '<ACCOUNT_ID>'}/{region}{profile_flag}")
        step += 1
    make_profile = f" PROFILE={args.profile}" if args.profile else ""
    print(
        f"  {step}. Check the config against the account:  make validate-config{make_profile}"
    )
    if network_envs:
        print(
            f"       {DIM}(checks the existing VPC's subnets, egress and endpoints too){NC}"
        )
    step += 1
    env_list = ",".join(environments)
    print(
        f"  {step}. Deploy:  cdk deploy --all -c environment={env_list}{profile_flag}"
    )
    print(f"       {DIM}or: make deploy{make_profile}{NC}")
    print()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
        warn("Cancelled. Nothing was written.")
        raise SystemExit(130) from None
