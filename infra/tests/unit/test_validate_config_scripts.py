"""``make validate-config`` / ``make network-discover`` (scripts/*.py).

Existing-VPC design. AWS is replaced by a
stub of ``AwsCli.run`` keyed on ``service Operation``; one test drives the real
subprocess path through a fake ``aws`` executable.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.custom_resources.test_network_checks import MODEL, PRIVATE, VPC_ID, Vpc, https_from

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "scripts"


def _load(name: str, filename: str):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


awscli = _load("_awscli", "_awscli.py")
validate = _load("validate_config_script", "validate-config.py")
discover = _load("network_discover_script", "network-discover.py")


# ---- the AWS CLI runner --------------------------------------------------------------


class TestAwsCli:
    def test_profile_only_when_set(self):
        assert "--profile" not in awscli.AwsCli().command("sts", "GetCallerIdentity", None, None)
        cmd = awscli.AwsCli(profile="prod-admin").command("sts", "GetCallerIdentity", None, None)
        assert cmd[cmd.index("--profile") + 1] == "prod-admin"

    def test_region_and_input_json(self):
        cmd = awscli.AwsCli(region="eu-west-1").command(
            "ec2", "DescribeVpcs", {"VpcIds": ["vpc-1"]}, None
        )
        assert cmd[:3] == ["aws", "ec2", "describe-vpcs"]
        assert json.loads(cmd[cmd.index("--cli-input-json") + 1]) == {"VpcIds": ["vpc-1"]}
        assert cmd[cmd.index("--region") + 1] == "eu-west-1"
        override = awscli.AwsCli(region="eu-west-1").command(
            "acm", "DescribeCertificate", {}, "us-east-1"
        )
        assert override[override.index("--region") + 1] == "us-east-1"

    @pytest.mark.parametrize(
        "op", ["CreateVpc", "DeleteSubnet", "PutParameter", "ModifyVpcAttribute"]
    )
    def test_refuses_anything_but_reads(self, op):
        with pytest.raises(ValueError, match="non-read-only"):
            awscli.AwsCli().command("ec2", op, None, None)

    def test_subprocess_path_and_error_parsing(self, tmp_path, monkeypatch):
        fake = tmp_path / "aws"
        fake.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$AWS_STUB_LOG"\n'
            'case "$2" in\n'
            '  get-caller-identity) echo \'{"Account": "123456789012"}\';;\n'
            '  *) echo "An error occurred (UnauthorizedOperation) when calling the X operation: '
            'You are not authorized" >&2; exit 254;;\n'
            "esac\n"
        )
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        log = tmp_path / "log"
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("AWS_STUB_LOG", str(log))
        aws = awscli.AwsCli(profile="p1", region="us-east-1")
        assert aws.run("sts", "GetCallerIdentity") == {"Account": "123456789012"}
        with pytest.raises(awscli.AwsCliError) as err:
            aws.run("ec2", "DescribeVpcs")
        assert err.value.code == "UnauthorizedOperation"
        assert "--profile p1" in log.read_text()

    def test_missing_cli(self, monkeypatch):
        monkeypatch.setattr(awscli.shutil, "which", lambda name: None)
        with pytest.raises(awscli.AwsCliMissing):
            awscli.AwsCli().run("sts", "GetCallerIdentity")


# ---- stubbed account -----------------------------------------------------------------


class Account:
    """Answers ``AwsCli.run`` from a table; unknown calls fail like a missing resource."""

    def __init__(self, vpc: Vpc | None = None, **overrides: Any) -> None:
        facts = (vpc or Vpc()).facts
        self.answers: dict[str, Any] = {
            "sts GetCallerIdentity": {
                "Account": "111122223333",
                "Arn": "arn:aws:sts::1:assumed-role/x",
            },
            "ssm GetParameter": {"Parameter": {"Value": "30"}},
            "cloudformation ListStacks": {"StackSummaries": []},
            "ec2 DescribeVpcs": {"Vpcs": [facts.vpc]},
            "ec2 DescribeAddresses": {"Addresses": []},
            "ec2 DescribeVpcAttribute": {
                "EnableDnsSupport": {"Value": True},
                "EnableDnsHostnames": {"Value": True},
            },
            "ec2 DescribeDhcpOptions": {"DhcpOptions": []},
            "ec2 DescribeSubnets": {"Subnets": facts.subnets},
            "ec2 DescribeRouteTables": {"RouteTables": facts.route_tables},
            "ec2 DescribeVpcEndpoints": {"VpcEndpoints": facts.vpc_endpoints},
            "ec2 DescribeNatGateways": {"NatGateways": facts.nat_gateways},
            "ec2 DescribeNetworkAcls": {"NetworkAcls": facts.network_acls},
            "service-quotas GetServiceQuota": None,
            "mediaconvert ListQueues": {"Queues": [{"Name": "Default", "Type": "SYSTEM"}]},
        }
        self.answers.update(overrides)
        self.calls: list[tuple[str, dict, str | None]] = []

    def run(self, service, operation, params=None, *, region=None, timeout=60):
        key = f"{service} {operation}"
        self.calls.append((key, params or {}, region))
        answer = self.answers.get(key, KeyError)
        if callable(answer) and answer is not KeyError:
            answer = answer(params or {})
        if answer is KeyError or answer is None:
            raise awscli.AwsCliError(key, "NotFound", f"stub has no answer for {key}")
        if isinstance(answer, awscli.AwsCliError):
            raise answer
        return answer


def _config(tmp_path: Path, **env: Any) -> Path:
    data = {
        "resource_prefix": "m2v",
        "environments": {
            "dev": {
                "aws_region": "us-east-1",
                "cognito": {
                    "initial_user": {"first_name": "A", "last_name": "B", "email": "a@example.com"}
                },
                **env,
            }
        },
    }
    path = tmp_path / "deploy-config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _run(monkeypatch, capsys, args: list[str], account: Account | None = None) -> tuple[int, dict]:
    account = account or Account()

    class _Stub(awscli.AwsCli):
        def run(self, service, operation, params=None, *, region=None, timeout=60):
            return account.run(service, operation, params, region=region or self.region)

    monkeypatch.setattr(validate, "AwsCli", _Stub)
    code = validate.main([*args, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out[out.index("{") :]) if "{" in out else {}


def _levels(report: dict, area_prefix: str) -> list[str]:
    return [f["level"] for f in report["findings"] if f["area"].startswith(area_prefix)]


EXISTING = {"network": {"existing_vpc": {"vpc_id": VPC_ID, "private_subnet_ids": PRIVATE}}}


class TestValidateConfig:
    def test_offline_checks_only_the_config(self, tmp_path, monkeypatch, capsys):
        account = Account()
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path)), "--offline"], account
        )
        assert code == 0
        assert [f["area"] for f in report["findings"]] == ["config"]
        assert account.calls == []

    def test_schema_error_fails_with_exit_1(self, tmp_path, monkeypatch, capsys):
        path = _config(
            tmp_path, network={"existing_vpc": {"vpc_id": "vpc-1", "private_subnet_ids": []}}
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(path), "--offline"])
        assert code == 1
        assert "vpc_id must look like" in report["findings"][0]["message"]

    def test_schema_error_online_reports_instead_of_crashing(self, tmp_path, monkeypatch, capsys):
        """Seen in a pipeline run: an online check of a schema-invalid file read the
        config again and raised a traceback instead of the finding."""
        path = _config(
            tmp_path, network={"existing_vpc": {"vpc_id": "vpc-1", "private_subnet_ids": []}}
        )
        account = Account()
        code, report = _run(monkeypatch, capsys, ["--config", str(path)], account)
        assert code == 1
        assert "vpc_id must look like" in report["findings"][0]["message"]
        assert account.calls == []

    def test_unreadable_yaml_is_exit_2(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "deploy-config.yaml"
        path.write_text("environments: [unclosed", encoding="utf-8")
        assert validate.main(["--config", str(path), "--offline"]) == 2

    def test_missing_file_is_exit_2(self, tmp_path):
        assert validate.main(["--config", str(tmp_path / "nope.yaml"), "--offline"]) == 2

    def test_unknown_environment_is_exit_2(self, tmp_path):
        assert (
            validate.main(["--config", str(_config(tmp_path)), "--env", "prod", "--offline"]) == 2
        )

    def test_no_credentials_is_exit_2(self, tmp_path, monkeypatch, capsys):
        account = Account(
            **{"sts GetCallerIdentity": awscli.AwsCliError("sts", "ExpiredToken", "expired")}
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 2
        # Nothing is reported as passing when nothing could be checked.
        assert report == {}

    def test_default_config_passes_and_checks_new_vpc_quotas(self, tmp_path, monkeypatch, capsys):
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))])
        assert code == 0, report
        assert _levels(report, "quota:vpcs") == ["pass"]
        assert _levels(report, "cdk-bootstrap") == ["pass"]

    def test_account_id_mismatch(self, tmp_path, monkeypatch, capsys):
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, account_id="999988887777"))]
        )
        assert code == 1
        assert _levels(report, "identity") == ["fail"]

    def test_unbootstrapped_region(self, tmp_path, monkeypatch, capsys):
        account = Account(
            **{"ssm GetParameter": awscli.AwsCliError("ssm", "ParameterNotFound", "")}
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 1
        finding = next(f for f in report["findings"] if f["area"] == "cdk-bootstrap")
        assert "cdk bootstrap aws://111122223333/us-east-1" in finding["fix"]

    def test_edge_region_is_also_checked(self, tmp_path, monkeypatch, capsys):
        account = Account()
        _run(
            monkeypatch,
            capsys,
            ["--config", str(_config(tmp_path, aws_region="eu-west-1"))],
            account,
        )
        regions = [r for key, _, r in account.calls if key == "ssm GetParameter"]
        assert regions == ["eu-west-1", "us-east-1"]

    def test_full_vpc_quota_fails(self, tmp_path, monkeypatch, capsys):
        account = Account(**{"ec2 DescribeVpcs": {"Vpcs": [{}] * 5}})
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 1
        assert _levels(report, "quota:vpcs") == ["fail"]

    def test_rerun_does_not_count_its_own_vpc_against_the_quotas(
        self, tmp_path, monkeypatch, capsys
    ):
        # The first run created m2v-dev-CoreStack with its VPC and two NAT addresses.
        def describe(p):
            if p.get("StackName") == "m2v-dev-CoreStack":
                return {"Stacks": [{"StackName": p["StackName"], "StackStatus": "CREATE_COMPLETE"}]}
            return None

        account = Account(
            **{
                "cloudformation DescribeStacks": describe,
                "ec2 DescribeAddresses": {"Addresses": [{}] * 4},
            }
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert _levels(report, "quota:elastic-ips") == ["skip"]
        assert _levels(report, "quota:vpcs") == ["skip"]
        assert "ec2 DescribeAddresses" not in [c[0] for c in account.calls]

    def test_fresh_deploy_still_checks_the_elastic_ip_quota(self, tmp_path, monkeypatch, capsys):
        account = Account(**{"ec2 DescribeAddresses": {"Addresses": [{}] * 4}})
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 1
        assert _levels(report, "quota:elastic-ips") == ["fail"]

    def test_existing_stacks_warn(self, tmp_path, monkeypatch, capsys):
        account = Account(
            **{
                "cloudformation ListStacks": {
                    "StackSummaries": [{"StackName": "m2v-dev-CoreStack"}]
                }
            }
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 0
        assert _levels(report, "prefix") == ["warn"]

    def test_mediaconvert_feed_quota(self, tmp_path, monkeypatch, capsys):
        account = Account(
            **{
                "mediaconvert ListQueues": {
                    "Queues": [
                        {
                            "Name": "other-dev-pipelines",
                            "Type": "CUSTOM",
                            "MaximumConcurrentFeeds": 2,
                        },
                        {
                            "Name": "m2v-dev-pipelines",
                            "Type": "CUSTOM",
                            "MaximumConcurrentFeeds": 2,
                        },
                    ]
                }
            }
        )
        code, report = _run(monkeypatch, capsys, ["--config", str(_config(tmp_path))], account)
        assert code == 1
        finding = next(f for f in report["findings"] if f["area"] == "mediaconvert")
        assert "reserve 2 of the account's 2" in finding["message"]

    def test_mediaconvert_skipped_when_reframe_off(self, tmp_path, monkeypatch, capsys):
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, reframe={"enabled": False}))]
        )
        assert _levels(report, "mediaconvert") == ["skip"]

    def test_existing_vpc_runs_the_shared_network_checks(self, tmp_path, monkeypatch, capsys):
        account = Account()
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **EXISTING))], account
        )
        assert code == 0, report
        assert _levels(report, "network:egress") == ["pass"] * 3
        assert any("will create model subnets" in f["message"] for f in report["findings"])
        assert "ec2 DescribeAddresses" not in [c[0] for c in account.calls]

    def test_existing_vpc_bad_model_subnet_fails(self, tmp_path, monkeypatch, capsys):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        rt = next(r for r in vpc.facts.route_tables if r["RouteTableId"] == "rtb-model-0")
        rt["Routes"].append(
            {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-0123456789abcdef0"}
        )
        network = {
            "network": {
                "existing_vpc": {
                    "vpc_id": VPC_ID,
                    "private_subnet_ids": PRIVATE,
                    "model_subnet_ids": MODEL,
                }
            }
        }
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **network))], Account(vpc)
        )
        assert code == 1
        assert _levels(report, "network:model-subnet") == ["fail", "pass", "pass"]

    def test_unconfirmed_egress_says_the_probe_decides(self, tmp_path, monkeypatch, capsys):
        vpc = Vpc()
        vpc.private_routes(
            0, [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "vgw-0onprem000000000"}]
        )
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **EXISTING))], Account(vpc)
        )
        assert code == 0
        warn = next(
            f for f in report["findings"] if f["area"] == "network:egress" and f["level"] == "warn"
        )
        assert "egress probe will confirm" in warn["fix"]

    def test_missing_permission_is_reported_not_passed(self, tmp_path, monkeypatch, capsys):
        account = Account(
            **{"ec2 DescribeSubnets": awscli.AwsCliError("ec2", "UnauthorizedOperation", "no")}
        )
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **EXISTING))], account
        )
        assert code == 1
        assert _levels(report, "network") == ["fail"]

    def test_cloudfront_certificate_checks(self, tmp_path, monkeypatch, capsys):
        cloudfront = {
            "cloudfront": {
                "custom_domain": {
                    "domain_name": "media.example.com",
                    "certificate_arn": "arn:aws:acm:us-east-1:111122223333:certificate/abc",
                }
            }
        }
        wrong = Account(
            **{
                "acm DescribeCertificate": {
                    "Certificate": {"Status": "ISSUED", "DomainName": "*.other.com"}
                }
            }
        )
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **cloudfront))], wrong
        )
        assert code == 1
        assert _levels(report, "cloudfront:certificate") == ["fail"]
        right = Account(
            **{
                "acm DescribeCertificate": {
                    "Certificate": {"Status": "ISSUED", "DomainName": "*.example.com"}
                }
            }
        )
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, **cloudfront))], right
        )
        assert _levels(report, "cloudfront:certificate") == ["pass"]
        assert [r for k, _, r in right.calls if k == "acm DescribeCertificate"] == ["us-east-1"]

    def test_kms_key_in_another_region(self, tmp_path, monkeypatch, capsys):
        arn = "arn:aws:kms:eu-west-1:111122223333:key/00000000-0000-0000-0000-000000000000"
        code, report = _run(
            monkeypatch, capsys, ["--config", str(_config(tmp_path, integrations_cmk_arn=arn))]
        )
        assert code == 1
        assert _levels(report, "kms") == ["fail"]


# ---- network-discover ----------------------------------------------------------------


class TestNetworkDiscover:
    def test_classifies_private_isolated_public(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        rows = discover.classify(vpc.facts)
        kinds = {r["subnet_id"]: r["kind"] for r in rows}
        assert {kinds[s] for s in PRIVATE} == {"private"}
        assert {kinds[s] for s in MODEL} == {"isolated"}
        assert kinds["subnet-0ccccccccccccccc1"] == "public"

    def test_suggests_private_subnets_and_isolated_model_subnets(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        existing = suggestion["network"]["existing_vpc"]
        assert existing["private_subnet_ids"] == PRIVATE
        assert existing["model_subnet_ids"] == MODEL
        assert suggestion["network"]["endpoints"] is True

    def test_skips_endpoints_the_vpc_already_has(self):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"])
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        assert suggestion["network"]["endpoints"] == {"s3": False}
        assert "model_subnet_ids" not in suggestion["network"]["existing_vpc"]

    def test_leaves_out_model_subnets_that_are_not_isolated_enough(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-model-1"], ep_id="vpce-model")
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        assert "model_subnet_ids" not in suggestion["network"]["existing_vpc"]

    def test_reports_a_customer_endpoint_media_lake_could_not_reach(self):
        vpc = Vpc()
        vpc.security_group("sg-cust", https_from("10.60.10.0/24"))
        vpc.endpoint("secretsmanager", "Interface", private_dns=True, groups=["sg-cust"])
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        assert suggestion["network"]["endpoints"] == {"secrets_manager": False}
        assert [p["level"] for p in suggestion["problems"]] == ["fail"]
        assert "does not allow HTTPS" in suggestion["problems"][0]["message"]

    def test_no_suggestion_without_two_private_azs(self):
        vpc = Vpc()
        for i in (1, 2):
            vpc.private_routes(i, [])
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        assert "network" not in suggestion
        assert "needs 2 or 3" in suggestion["reason"]

    def test_suggested_yaml_validates(self, tmp_path):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"])
        suggestion = discover.suggest("us-east-1", VPC_ID, vpc.facts, discover.classify(vpc.facts))
        block = yaml.safe_load("x:\n" + discover.render_yaml(suggestion))["x"]
        from config.models.network_models import NetworkConfig

        net = NetworkConfig.model_validate(block["network"])
        assert net.existing_vpc.private_subnet_ids == PRIVATE
        assert net.endpoints.s3 is False

    def test_main_lists_vpcs_and_needs_a_region(self, monkeypatch, capsys):
        account = Account()

        class _Stub(awscli.AwsCli):
            def run(self, service, operation, params=None, *, region=None, timeout=60):
                return account.run(service, operation, params, region=region or self.region)

            def configured_region(self):
                return None

        monkeypatch.setattr(discover, "AwsCli", _Stub)
        assert discover.main([]) == 2
        assert discover.main(["--region", "us-east-1", "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["vpcs"][0]["vpc_id"] == VPC_ID
