#!/usr/bin/env python3
"""Check a Media Lake deploy config before deploying it (``make validate-config``).

Existing-VPC design.

Step 1 (no AWS access) loads the file through the CDK app's own ``ConfigManager``: the
same loader, merge with ``infra/base-config.json`` and Pydantic models ``cdk synth``
uses, so any error synth would raise is raised here with the same message.

Step 2 (read-only AWS CLI calls, skipped with ``--offline``) checks each environment
against its account and region: identity, CDK bootstrap, existing stacks, the
existing-VPC network checks shared with the deploy-time lookup, new-VPC and
MediaConvert quotas, CloudFront certificate / hosted zone / WAF, KMS, federation
secrets, the Bedrock model and the config bucket.

Exit codes: 0 nothing failed, 1 a check failed, 2 usage, config-load or credentials
error.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _awscli import INFRA, AwsCli, AwsCliError, AwsCliMissing, import_infra  # noqa: E402

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"
_MARK = {PASS: "✓", WARN: "!", FAIL: "✗", SKIP: "-"}
_COLOR = {PASS: "\033[0;32m", WARN: "\033[1;33m", FAIL: "\033[0;31m", SKIP: "\033[0;90m"}
_NC = "\033[0m"

#: ``cdk.out/manifest.json`` asks for at most this bootstrap version (asset publishing
#: with the lookup role). Raise it when a newer synthesizer feature needs more.
MIN_BOOTSTRAP_VERSION = 8
#: Service Quotas codes.
QUOTA_VPCS = ("vpc", "L-F678F1CE", 5)
QUOTA_EIPS = ("ec2", "L-0263D0A3", 5)
QUOTA_INFERENCE_FEEDS = ("elemental-inference", "L-EB1E4A1B", 2)
#: A created VPC has two NAT gateways, each with an Elastic IP.
NEW_VPC_EIPS = 2


@dataclass
class Result:
    env: str
    area: str
    level: str
    message: str
    fix: str = ""
    subject: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "environment": self.env,
            "area": self.area,
            "level": self.level,
            "subject": self.subject,
            "message": self.message,
            "fix": self.fix,
        }


@dataclass
class EnvContext:
    name: str
    region: str
    prefix: str
    env_config: Any
    merged: Any
    deploy: Any
    aws: AwsCli
    identity: dict[str, Any] = field(default_factory=dict)
    results: list[Result] = field(default_factory=list)

    def add(self, area: str, level: str, message: str, fix: str = "", subject: str = "") -> None:
        self.results.append(Result(self.name, area, level, message, fix, subject))


# --------------------------------------------------------------------------------------
# The config itself
# --------------------------------------------------------------------------------------


class ConfigLoadError(Exception):
    pass


def load_config(path: Path) -> tuple[Any, Path]:
    """A ``ConfigManager`` over ``path``, using the repo's base config and env layers.

    ``ConfigManager`` reads ``deploy-config.yaml`` from a project root next to
    ``base-config.json`` and ``config/environments``. For a file elsewhere, a temporary
    root links those to the repo's and holds a copy of the file.
    """
    import_infra()
    try:
        from config.config_manager import ConfigManager
    except ImportError as e:
        raise ConfigLoadError(
            f"the CDK app's Python dependencies are not installed ({e}). Run 'make venv' "
            "or: pip install -r infra/requirements.txt"
        ) from e
    if not path.is_file():
        raise ConfigLoadError(f"{path} not found. Run 'make deploy-configure' to create it.")
    root = path.parent
    if path.resolve() != (INFRA / "deploy-config.yaml").resolve():
        root = Path(tempfile.mkdtemp(prefix="medialake-validate-"))
        (root / "deploy-config.yaml").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        (root / "base-config.json").symlink_to(INFRA / "base-config.json")
        (root / "config").symlink_to(INFRA / "config")
    return ConfigManager(root), root


def _clean(error: Exception) -> str:
    """A Pydantic error without its documentation-link lines."""
    lines = [line for line in str(error).splitlines() if "errors.pydantic.dev" not in line]
    return "\n           ".join(lines)


def check_config(
    manager: Any, selected: list[str] | None, offline: bool = False
) -> tuple[list[str], list[Result]]:
    """Validate the file and each selected environment's merged config."""
    results: list[Result] = []
    from config.errors import ValidationError
    from pydantic import ValidationError as PydanticValidationError

    try:
        deploy = manager.deploy_config
    except (ValidationError, PydanticValidationError) as e:
        # A schema error is a failed check (exit 1); unreadable YAML is a usage error.
        return [], [Result("*", "config", FAIL, f"deploy-config.yaml is not valid: {_clean(e)}")]
    except Exception as e:  # noqa: BLE001 - YAML syntax, missing file
        raise ConfigLoadError(f"deploy-config.yaml cannot be read:\n{e}") from e
    names = list(deploy.environments)
    if selected:
        unknown = [n for n in selected if n not in names]
        if unknown:
            raise ConfigLoadError(
                f"environment(s) {unknown} not in the config; it has: {', '.join(names)}"
            )
        names = selected
    for name in names:
        if deploy.config_bucket and offline:
            # S3 config mode merges files from the bucket, which needs AWS access.
            results.append(
                Result(
                    name,
                    "config",
                    SKIP,
                    f"deploy-config.yaml is valid; the merge with s3://{deploy.config_bucket} "
                    "needs AWS access, so it is skipped offline",
                )
            )
            continue
        try:
            manager.get_config(name)
            results.append(Result(name, "config", PASS, "matches the CDK app's config model"))
        except Exception as e:  # noqa: BLE001 - every config error is a finding
            results.append(
                Result(name, "config", FAIL, _clean(e), "Fix the setting named above, then rerun.")
            )
    return names, results


# --------------------------------------------------------------------------------------
# The account
# --------------------------------------------------------------------------------------

Check = Callable[[EnvContext], None]
CHECKS: list[tuple[str, Check]] = []


def check(area: str) -> Callable[[Check], Check]:
    def register(fn: Check) -> Check:
        CHECKS.append((area, fn))
        return fn

    return register


def _quota(ctx: EnvContext, spec: tuple[str, str, int], region: str | None = None) -> int:
    service, code, default = spec
    for op in ("GetServiceQuota", "GetAWSDefaultServiceQuota"):
        try:
            resp = ctx.aws.run(
                "service-quotas",
                op,
                {"ServiceCode": service, "QuotaCode": code},
                region=region or ctx.region,
            )
            return int(resp["Quota"]["Value"])
        except (AwsCliError, KeyError, ValueError):
            continue
    return default


@check("identity")
def check_identity(ctx: EnvContext) -> None:
    expected = ctx.env_config.account_id
    account = ctx.identity.get("Account", "")
    if expected and expected != account:
        ctx.add(
            "identity",
            FAIL,
            f"credentials are for account {account}, but the environment sets account_id "
            f"{expected}.",
            "Use credentials for that account (PROFILE=<name>), or change account_id.",
        )
    else:
        ctx.add("identity", PASS, f"account {account}")


def _bootstrap(ctx: EnvContext, region: str) -> None:
    try:
        version = int(
            ctx.aws.run(
                "ssm",
                "GetParameter",
                {"Name": "/cdk-bootstrap/hnb659fds/version"},
                region=region,
            )["Parameter"]["Value"]
        )
    except AwsCliError as e:
        if e.code == "ParameterNotFound":
            ctx.add(
                "cdk-bootstrap",
                FAIL,
                f"{region} is not CDK-bootstrapped.",
                f"cdk bootstrap aws://{ctx.identity.get('Account')}/{region}",
                region,
            )
            return
        raise
    if version < MIN_BOOTSTRAP_VERSION:
        ctx.add(
            "cdk-bootstrap",
            FAIL,
            f"{region} has bootstrap version {version}; the app needs {MIN_BOOTSTRAP_VERSION}+.",
            f"cdk bootstrap aws://{ctx.identity.get('Account')}/{region}",
            region,
        )
    else:
        ctx.add("cdk-bootstrap", PASS, f"{region} bootstrap version {version}", subject=region)


@check("cdk-bootstrap")
def check_bootstrap(ctx: EnvContext) -> None:
    _bootstrap(ctx, ctx.region)
    # EdgeStack (CloudFront WAF and certificate) always deploys to us-east-1.
    if ctx.region != "us-east-1":
        _bootstrap(ctx, "us-east-1")


@check("prefix")
def check_prefix(ctx: EnvContext) -> None:
    resp = ctx.aws.run(
        "cloudformation",
        "ListStacks",
        {
            "StackStatusFilter": [
                "CREATE_IN_PROGRESS",
                "CREATE_FAILED",
                "CREATE_COMPLETE",
                "ROLLBACK_IN_PROGRESS",
                "ROLLBACK_FAILED",
                "ROLLBACK_COMPLETE",
                "DELETE_IN_PROGRESS",
                "DELETE_FAILED",
                "UPDATE_IN_PROGRESS",
                "UPDATE_COMPLETE",
                "UPDATE_ROLLBACK_COMPLETE",
                "UPDATE_ROLLBACK_FAILED",
                "IMPORT_COMPLETE",
            ]
        },
    )
    mine = [
        s["StackName"]
        for s in resp.get("StackSummaries", [])
        if s["StackName"].startswith(f"{ctx.prefix}-{ctx.name}-")
    ]
    if mine:
        ctx.add(
            "prefix",
            WARN,
            f"{len(mine)} stack(s) named {ctx.prefix}-{ctx.name}-* already exist "
            f"(e.g. {mine[0]}); the deploy will update them. Media Lake supports greenfield "
            "deployments only.",
            "Use another resource_prefix, or remove the old deployment first.",
        )
    else:
        ctx.add("prefix", PASS, f"no existing {ctx.prefix}-{ctx.name}-* stacks")


@check("network")
def check_network(ctx: EnvContext) -> None:
    from custom_resources.network_lookup import checks

    network = ctx.merged.network
    if network.existing_vpc is None:
        ctx.add("network", PASS, "Media Lake creates its own VPC")
        _check_new_vpc_quotas(ctx)
        return
    existing = network.existing_vpc
    from constants import EventsV2, VpcEndpoints

    # The additional endpoints are checked too (private DNS, clashes), as the deploy does.
    endpoints = [
        e
        for e in network.endpoints.enabled()
        if e != "eventbridge_v2" or EventsV2.supported(ctx.region)
    ] + VpcEndpoints.split_by_offer(network.endpoints.enabled_extra(), ctx.region)[0]
    inputs = checks.NetworkInputs(
        region=ctx.region,
        vpc_id=existing.vpc_id,
        private_subnet_ids=list(existing.private_subnet_ids),
        model_subnet_ids=list(existing.model_subnet_ids),
        model_subnet_cidrs=list(existing.model_subnet_cidrs),
        model_subnet_mask=existing.model_subnet_mask,
        models_use_private_subnets=existing.models_use_private_subnets,
        endpoints=endpoints,
        resource_prefix=ctx.prefix,
        environment=ctx.name,
    )
    facts = checks.collect(ctx.aws.ec2_call(ctx.region), existing.vpc_id)
    report = checks.evaluate(inputs, facts)
    for f in report.findings:
        fix = f.fix
        if f.check == "egress" and f.level == checks.WARN:
            fix = "The deploy-time egress probe will confirm this; " + fix[0].lower() + fix[1:]
        ctx.add(f"network:{f.check}", f.level, f.message, fix, f.subject)
    if report.ok and existing.models_use_private_subnets:
        ctx.add(
            "network:model-subnets",
            PASS,
            "runtime models will run in the private subnets "
            + ", ".join(existing.private_subnet_ids),
        )
    elif report.ok and report.model_cidrs:
        ctx.add(
            "network:model-subnets",
            PASS,
            "Media Lake will create model subnets " + ", ".join(report.model_cidrs),
        )


def _own_core_stack(ctx: EnvContext) -> str | None:
    """The name of this deployment's CoreStack when it already exists, else None.

    A rerun of a deploy whose first run created the VPC must not count that VPC and its
    NAT Elastic IPs against the quotas a second time.
    """
    name = f"{ctx.prefix}-{ctx.name}-CoreStack"
    try:
        resp = ctx.aws.run(
            "cloudformation", "DescribeStacks", {"StackName": name}, region=ctx.region
        )
    except AwsCliError:
        return None
    stacks = resp.get("Stacks", [])
    if stacks and stacks[0].get("StackStatus") != "DELETE_COMPLETE":
        return name
    return None


def _check_new_vpc_quotas(ctx: EnvContext) -> None:
    own = _own_core_stack(ctx)
    if own:
        for area in ("quota:vpcs", "quota:elastic-ips"):
            ctx.add(area, SKIP, f"{own} already exists, so its VPC and NAT addresses are in place")
        return
    vpcs = len(ctx.aws.run("ec2", "DescribeVpcs", region=ctx.region).get("Vpcs", []))
    vpc_quota = _quota(ctx, QUOTA_VPCS)
    if vpcs + 1 > vpc_quota:
        ctx.add(
            "quota:vpcs",
            FAIL,
            f"{vpcs} VPCs exist and the quota is {vpc_quota}; Media Lake needs one more.",
            "Raise 'VPCs per Region' in Service Quotas, or deploy into an existing VPC "
            "(network.existing_vpc).",
        )
    else:
        ctx.add("quota:vpcs", PASS, f"{vpcs} of {vpc_quota} VPCs used")
    eips = len(ctx.aws.run("ec2", "DescribeAddresses", region=ctx.region).get("Addresses", []))
    eip_quota = _quota(ctx, QUOTA_EIPS)
    if eips + NEW_VPC_EIPS > eip_quota:
        ctx.add(
            "quota:elastic-ips",
            FAIL,
            f"{eips} Elastic IPs exist and the quota is {eip_quota}; the new VPC's NAT "
            f"gateways need {NEW_VPC_EIPS}.",
            "Raise 'EC2-VPC Elastic IPs' in Service Quotas, release unused addresses, or deploy "
            "into an existing VPC.",
        )
    else:
        ctx.add("quota:elastic-ips", PASS, f"{eips} of {eip_quota} Elastic IPs used")


@check("mediaconvert")
def check_mediaconvert(ctx: EnvContext) -> None:
    if not ctx.env_config.reframe.enabled:
        ctx.add("mediaconvert", SKIP, "reframe is off; no MediaConvert queues are created")
        return
    wanted = ctx.env_config.mediaconvert.max_concurrent_feeds
    own = f"{ctx.prefix}-{ctx.name}-"
    queues = ctx.aws.run("mediaconvert", "ListQueues", region=ctx.region).get("Queues", [])
    used = 0
    for queue in queues:
        if queue.get("Name", "").startswith(own):
            continue
        feeds = queue.get("MaximumConcurrentFeeds")
        if feeds is None and queue.get("Type") == "CUSTOM":
            feeds = (
                ctx.aws.run("mediaconvert", "GetQueue", {"Name": queue["Name"]}, region=ctx.region)
                .get("Queue", {})
                .get("MaximumConcurrentFeeds", 0)
            )
        used += int(feeds or 0)
    quota = _quota(ctx, QUOTA_INFERENCE_FEEDS)
    if used + wanted > quota:
        ctx.add(
            "mediaconvert",
            FAIL,
            f"other MediaConvert queues already reserve {used} of the account's {quota} "
            f"Elemental Inference feeds; Media Lake's queue asks for {wanted}.",
            "Set reframe.enabled: false, lower mediaconvert.max_concurrent_feeds, remove the "
            "other queue's feeds, or raise 'Active feeds per account' in Service Quotas.",
        )
    else:
        ctx.add("mediaconvert", PASS, f"{used} + {wanted} of {quota} Elemental Inference feeds")


def _arn_parts(arn: str) -> list[str]:
    return arn.split(":", 5)


@check("cloudfront")
def check_cloudfront(ctx: EnvContext) -> None:
    cf = ctx.env_config.cloudfront
    domain = cf.custom_domain
    did = False
    if domain and domain.certificate_arn:
        did = True
        try:
            cert = ctx.aws.run(
                "acm",
                "DescribeCertificate",
                {"CertificateArn": domain.certificate_arn},
                region="us-east-1",
            )["Certificate"]
        except AwsCliError as e:
            ctx.add(
                "cloudfront:certificate",
                FAIL,
                f"certificate {domain.certificate_arn} cannot be read: {e.message}",
                "CloudFront needs an ACM certificate in us-east-1 in this account.",
            )
        else:
            names = {cert.get("DomainName", ""), *cert.get("SubjectAlternativeNames", [])}
            covered = any(
                fnmatch.fnmatch(domain.domain_name, n)
                and (not n.startswith("*.") or domain.domain_name.count(".") == n.count("."))
                for n in names
            )
            if cert.get("Status") != "ISSUED":
                ctx.add(
                    "cloudfront:certificate",
                    FAIL,
                    f"certificate status is {cert.get('Status')}, not ISSUED.",
                    "Finish the certificate's DNS validation.",
                )
            elif not covered:
                ctx.add(
                    "cloudfront:certificate",
                    FAIL,
                    f"certificate covers {sorted(names)}, not {domain.domain_name}.",
                    "Use a certificate for the custom domain.",
                )
            else:
                ctx.add("cloudfront:certificate", PASS, f"issued for {domain.domain_name}")
    if domain and domain.hosted_zone_id:
        did = True
        try:
            zone = ctx.aws.run("route53", "GetHostedZone", {"Id": domain.hosted_zone_id})
        except AwsCliError as e:
            ctx.add(
                "cloudfront:hosted-zone",
                FAIL,
                f"hosted zone {domain.hosted_zone_id} cannot be read: {e.message}",
            )
        else:
            name = zone["HostedZone"]["Name"].rstrip(".")
            if name != (domain.hosted_zone_name or "").rstrip("."):
                ctx.add(
                    "cloudfront:hosted-zone",
                    FAIL,
                    f"hosted zone {domain.hosted_zone_id} is {name}, not {domain.hosted_zone_name}.",
                    "Set hosted_zone_name to the zone's name.",
                )
            else:
                ctx.add("cloudfront:hosted-zone", PASS, f"{domain.hosted_zone_id} is {name}")
    if cf.waf.web_acl_arn:
        did = True
        parts = cf.waf.web_acl_arn.split("/")
        try:
            ctx.aws.run(
                "wafv2",
                "GetWebAcl",
                {"Scope": "CLOUDFRONT", "Name": parts[-2], "Id": parts[-1]},
                region="us-east-1",
            )
            ctx.add("cloudfront:waf", PASS, f"WebACL {parts[-2]} exists")
        except AwsCliError as e:
            ctx.add(
                "cloudfront:waf",
                FAIL,
                f"WebACL {cf.waf.web_acl_arn} cannot be read: {e.message}",
                "Use a CLOUDFRONT-scope WebACL in this account.",
            )
    if not did:
        ctx.add("cloudfront", SKIP, "no custom domain, certificate or WebACL configured")


@check("kms")
def check_kms(ctx: EnvContext) -> None:
    arn = ctx.env_config.integrations_cmk_arn
    if not arn:
        ctx.add("kms", SKIP, "no integrations_cmk_arn")
        return
    key_region = _arn_parts(arn)[3]
    if key_region != ctx.region:
        ctx.add(
            "kms",
            FAIL,
            f"integrations_cmk_arn is in {key_region}, the environment in {ctx.region}.",
            "Use a key in the environment's region.",
        )
        return
    try:
        meta = ctx.aws.run("kms", "DescribeKey", {"KeyId": arn}, region=key_region)["KeyMetadata"]
    except AwsCliError as e:
        ctx.add("kms", FAIL, f"key {arn} cannot be read: {e.message}")
        return
    if meta.get("KeyState") != "Enabled":
        ctx.add("kms", FAIL, f"key {arn} is {meta.get('KeyState')}.", "Enable the key.")
    else:
        ctx.add("kms", PASS, "integrations key is enabled")


@check("federation")
def check_federation(ctx: EnvContext) -> None:
    federation = ctx.env_config.cognito.federation
    secrets = [
        (idp.idp_id, idp.client_secret_ssm)
        for idp in (federation.idps if federation else [])
        if idp.client_secret_ssm
    ]
    if not secrets:
        ctx.add("federation", SKIP, "no OIDC client secrets referenced")
        return
    for idp_id, ref in secrets:
        try:
            if ref.startswith("arn:"):
                region = _arn_parts(ref)[3] or ctx.region
                ctx.aws.run("secretsmanager", "DescribeSecret", {"SecretId": ref}, region=region)
            else:
                found = ctx.aws.run(
                    "ssm",
                    "DescribeParameters",
                    {"ParameterFilters": [{"Key": "Name", "Option": "Equals", "Values": [ref]}]},
                    region=ctx.region,
                ).get("Parameters", [])
                if not found:
                    raise AwsCliError("ssm describe-parameters", "ParameterNotFound", ref)
            ctx.add("federation", PASS, f"{idp_id}: client secret exists", subject=idp_id)
        except AwsCliError as e:
            ctx.add(
                "federation",
                FAIL,
                f"{idp_id}: client secret {ref} not found ({e.code or e.message}).",
                "Create it (the value is never read here), or fix client_secret_ssm.",
                idp_id,
            )


@check("bedrock")
def check_bedrock(ctx: EnvContext) -> None:
    model = ctx.env_config.interface_agent_model_id
    if not model:
        ctx.add("bedrock", SKIP, "interface_agent_model_id not set; the default applies")
        return
    try:
        if model.split(".", 1)[0] in ("us", "eu", "apac", "global", "us-gov", "jp", "au", "ca"):
            ctx.aws.run(
                "bedrock",
                "GetInferenceProfile",
                {"inferenceProfileIdentifier": model},
                region=ctx.region,
            )
        else:
            ctx.aws.run(
                "bedrock", "GetFoundationModel", {"modelIdentifier": model}, region=ctx.region
            )
        ctx.add("bedrock", PASS, f"{model} is available in {ctx.region}")
    except AwsCliError as e:
        ctx.add(
            "bedrock",
            WARN,
            f"{model} is not available in {ctx.region} ({e.code or e.message}).",
            "Check the model id and region; model access can also be granted after the deploy.",
        )


@check("config-bucket")
def check_config_bucket(ctx: EnvContext) -> None:
    bucket = ctx.deploy.config_bucket
    if not bucket:
        ctx.add("config-bucket", SKIP, "local config mode")
        return
    try:
        ctx.aws.run("s3api", "HeadBucket", {"Bucket": bucket})
        ctx.add("config-bucket", PASS, f"{bucket} is readable")
    except AwsCliError as e:
        ctx.add("config-bucket", FAIL, f"config bucket {bucket}: {e.code or e.message}")


def run_account_checks(ctx: EnvContext) -> None:
    for area, fn in CHECKS:
        try:
            fn(ctx)
        except AwsCliError as e:
            ctx.add(
                area,
                FAIL,
                f"could not check: {e}",
                "The credentials need read access for this check (see the message).",
            )


# --------------------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------------------


def _print(results: list[Result], color: bool) -> None:
    current = None
    for r in results:
        if r.env != current:
            current = r.env
            print(f"\nEnvironment {r.env}")
        mark = _MARK[r.level]
        start, end = (_COLOR[r.level], _NC) if color else ("", "")
        subject = f" {r.subject}" if r.subject and r.subject not in r.message else ""
        print(f"  {start}{mark} {r.level:<4}{end} {r.area}{subject}: {r.message}")
        if r.fix and r.level in (FAIL, WARN):
            print(f"         fix: {r.fix}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", default=str(INFRA / "deploy-config.yaml"), help="deploy-config.yaml path"
    )
    parser.add_argument(
        "--env", action="append", default=[], help="environment(s) to check (default: all)"
    )
    parser.add_argument("--profile", default=None, help="AWS CLI profile (default chain if unset)")
    parser.add_argument("--offline", action="store_true", help="config checks only, no AWS calls")
    parser.add_argument("--json", action="store_true", help="print findings as JSON")
    args = parser.parse_args(argv)
    selected = [e for item in args.env for e in item.split(",") if e]
    color = sys.stdout.isatty() and not args.json

    try:
        manager, _root = load_config(Path(args.config))
        names, results = check_config(manager, selected, args.offline)
    except ConfigLoadError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2

    contexts: list[EnvContext] = []
    # No environment names means the file itself failed validation: nothing to check
    # against an account, and manager.deploy_config would raise the same error again.
    if not args.offline and names:
        aws = AwsCli(profile=args.profile)
        deploy = manager.deploy_config
        for name in names:
            if any(r.env == name and r.level == FAIL for r in results):
                results.append(
                    Result(name, "account", SKIP, "skipped until the config errors are fixed")
                )
                continue
            merged = manager.get_config(name)
            region = manager.get_environment_region(name)
            ctx = EnvContext(
                name=name,
                region=region,
                prefix=merged.deployment.resource_prefix,
                env_config=deploy.environments[name],
                merged=merged,
                deploy=deploy,
                aws=aws.with_region(region),
            )
            try:
                ctx.identity = ctx.aws.run("sts", "GetCallerIdentity")
            except AwsCliMissing as e:
                print(
                    f"✗ {e}. Install it, or use OFFLINE=1 for the config checks only.",
                    file=sys.stderr,
                )
                return 2
            except AwsCliError as e:
                print(
                    f"✗ no usable AWS credentials ({e.message or e.code}). Set PROFILE=<name>, "
                    "log in (aws sso login / ada), or use OFFLINE=1 for the config checks only.",
                    file=sys.stderr,
                )
                return 2
            if not args.json:
                who = (
                    f"account {ctx.identity.get('Account')}, caller "
                    f"{ctx.identity.get('Arn')}, region {region}"
                    + (f", profile {args.profile}" if args.profile else "")
                )
                print(f"Checking {name} with {who}")
            run_account_checks(ctx)
            contexts.append(ctx)
    for ctx in contexts:
        results.extend(ctx.results)
    results.sort(key=lambda r: names.index(r.env) if r.env in names else 0)

    failed = [r for r in results if r.level == FAIL]
    warned = [r for r in results if r.level == WARN]
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not failed,
                    "offline": args.offline,
                    "findings": [r.as_dict() for r in results],
                },
                indent=2,
            )
        )
    else:
        _print(results, color)
        if args.offline:
            print("\nOffline: account checks skipped.")
        print(
            f"\n{'✗' if failed else '✓'} {len(failed)} failed, {len(warned)} warning(s), "
            f"{sum(r.level == PASS for r in results)} passed"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
