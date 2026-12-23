"""scripts/resolve-deploy-config.py: checks, outputs, and fail-closed exit codes.

No AWS call is made: S3 and SSM are stubbed, STS is a fake.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from pathlib import Path

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from config.errors import ConfigurationError
from config.external_source import applied_external_config

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "resolve-deploy-config.py"
USER = {"first_name": "Local", "last_name": "Admin", "email": "local@example.com"}
ACCOUNT = "123456789012"


def _load():
    spec = importlib.util.spec_from_file_location("resolve_deploy_config", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rdc = _load()


def _local(prefix: str = "ml2") -> dict:
    return {
        "resource_prefix": prefix,
        "environments": {
            "dev": {"aws_region": "us-east-1", "cognito": {"initial_user": dict(USER)}}
        },
    }


def _never_live(_name: str, _region: str) -> bool:
    return False


def test_resolve_external_wins_and_validates():
    effective, report, warnings = rdc.resolve(
        _local(),
        {"environments": {"dev": {"connector_sync": {"intake_reserved_concurrency": 9}}}},
        environment="dev",
        caller_account=ACCOUNT,
        ssm_exists=_never_live,
    )
    assert effective["environments"]["dev"]["connector_sync"]["intake_reserved_concurrency"] == 9
    assert report.changed == ["environments.dev.connector_sync"]
    assert warnings == []


def test_resolve_rejects_an_invalid_effective_config():
    with pytest.raises(Exception, match="not_a_setting"):
        rdc.resolve(
            _local(),
            {"environments": {"dev": {"not_a_setting": 1}}},
            environment="dev",
            caller_account=ACCOUNT,
            ssm_exists=_never_live,
        )


def test_resolve_unknown_environment():
    with pytest.raises(ConfigurationError, match="'prod'"):
        rdc.resolve(
            _local(), {}, environment="prod", caller_account=ACCOUNT, ssm_exists=_never_live
        )


def test_account_bound_elsewhere_stops():
    external = {"environments": {"dev": {"account_id": "999999999999"}}}
    with pytest.raises(ConfigurationError, match="999999999999"):
        rdc.resolve(
            _local(), external, environment="dev", caller_account=ACCOUNT, ssm_exists=_never_live
        )


def test_account_bound_to_the_caller_is_fine():
    external = {"environments": {"dev": {"account_id": ACCOUNT}}}
    effective, _, _ = rdc.resolve(
        _local(), external, environment="dev", caller_account=ACCOUNT, ssm_exists=_never_live
    )
    assert effective["environments"]["dev"]["account_id"] == ACCOUNT


def test_prefix_change_away_from_a_live_deployment_stops():
    seen: list[tuple[str, str]] = []

    def live(name: str, region: str) -> bool:
        seen.append((name, region))
        return name == "/ml2/dev/source/revision"

    with pytest.raises(ConfigurationError, match="second Media Lake"):
        rdc.resolve(
            _local(),
            {"resource_prefix": "ext"},
            environment="dev",
            caller_account=ACCOUNT,
            ssm_exists=live,
        )
    assert seen == [("/ml2/dev/source/revision", "us-east-1")]


def test_prefix_change_allowed_is_a_warning():
    _, _, warnings = rdc.resolve(
        _local(),
        {"resource_prefix": "ext"},
        environment="dev",
        caller_account=ACCOUNT,
        ssm_exists=lambda name, _r: name == "/ml2/dev/source/revision",
        allow_prefix_change=True,
    )
    assert len(warnings) == 1 and "'ml2'" in warnings[0] and "'ext'" in warnings[0]


def test_prefix_change_with_no_live_deployment_is_fine():
    effective, _, warnings = rdc.resolve(
        _local(),
        {"resource_prefix": "ext"},
        environment="dev",
        caller_account=ACCOUNT,
        ssm_exists=_never_live,
    )
    assert rdc.environment_prefix(effective, "dev") == "ext"
    assert warnings == []


def test_previous_prefix_catches_a_change_between_two_external_prefixes():
    with pytest.raises(ConfigurationError, match="'ext1'"):
        rdc.resolve(
            _local(),
            {"resource_prefix": "ext2"},
            environment="dev",
            caller_account=ACCOUNT,
            ssm_exists=lambda name, _r: name == "/ext1/dev/source/revision",
            previous_prefix="ext1",
        )


def test_same_prefix_never_queries_ssm():
    def boom(_name: str, _region: str) -> bool:
        raise AssertionError("SSM must not be read when the prefix is unchanged")

    rdc.resolve(
        _local(), {"tags": {"a": "b"}}, environment="dev", caller_account=ACCOUNT, ssm_exists=boom
    )


def test_env_file_lines():
    effective = {
        "resource_prefix": "top",
        "environments": {"dev": {"aws_region": "eu-west-1", "resource_prefix": "envp"}},
    }
    assert rdc.env_file_lines(effective, "dev") == (
        "EFFECTIVE_PREFIX=envp\nEFFECTIVE_REGION=eu-west-1\n"
    )


# --- main(): the CLI with stubbed AWS ---------------------------------------------------


class _FakeSession:
    def __init__(self, document: bytes, *, s3_error: str | None = None):
        self.s3 = boto3.client(
            "s3",
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",  # noqa: S106
        )
        self.stub = Stubber(self.s3)
        if s3_error:
            self.stub.add_client_error("get_object", service_error_code=s3_error)
        else:
            self.stub.add_response(
                "get_object",
                {
                    "Body": StreamingBody(io.BytesIO(document), len(document)),
                    "ContentLength": len(document),
                    "VersionId": "v1",
                    "ETag": '"e"',
                },
                {"Bucket": "cfg-bucket", "Key": "dev.yaml", "ExpectedBucketOwner": ACCOUNT},
            )
        self.stub.activate()

    def client(self, service: str, **_kwargs):
        if service == "s3":
            return self.s3
        if service == "sts":
            return type("Sts", (), {"get_caller_identity": lambda _s: {"Account": ACCOUNT}})()
        if service == "ssm":
            # Nothing is deployed under any prefix.
            def get_parameter(_self, Name):  # noqa: N803 - boto3 keyword
                raise ClientError(
                    {"Error": {"Code": "ParameterNotFound", "Message": Name}}, "GetParameter"
                )

            return type("Ssm", (), {"get_parameter": get_parameter})()
        raise AssertionError(f"unexpected client {service}")


@pytest.fixture
def files(tmp_path):
    config = tmp_path / "deploy-config.yaml"
    config.write_text(yaml.safe_dump(_local()), encoding="utf-8")
    return tmp_path, config


def test_main_writes_effective_stamp_and_env_file(files, monkeypatch, capsys):
    tmp, config = files
    doc = b"environments:\n  dev:\n    alarm_email: ops@example.com\n"
    monkeypatch.setattr(boto3.session, "Session", lambda **_kw: _FakeSession(doc))
    out = tmp / "effective.yaml"
    env_file = tmp / "build.env"
    code = rdc.main(
        [
            "--external",
            "s3://cfg-bucket/dev.yaml",
            "--config",
            str(config),
            "--out",
            str(out),
            "--environment",
            "dev",
            "--env-file",
            str(env_file),
        ]
    )
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# GENERATED by scripts/resolve-deploy-config.py")
    assert yaml.safe_load(text)["environments"]["dev"]["alarm_email"] == "ops@example.com"
    stamp = json.loads((tmp / "deploy-config.external.json").read_text(encoding="utf-8"))
    assert stamp["version_id"] == "v1" and stamp["changed"] == ["environments.dev.alarm_email"]
    assert stamp["effective_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert applied_external_config(out).startswith("s3://cfg-bucket/dev.yaml@v1 ")
    assert (
        env_file.read_text(encoding="utf-8") == "EFFECTIVE_PREFIX=ml2\nEFFECTIVE_REGION=us-east-1\n"
    )
    printed = capsys.readouterr().out
    assert "changed: environments.dev.alarm_email" in printed
    assert "ops@example.com" not in printed


def test_main_fails_closed_and_writes_nothing(files, monkeypatch, capsys):
    tmp, config = files
    monkeypatch.setattr(
        boto3.session, "Session", lambda **_kw: _FakeSession(b"", s3_error="AccessDenied")
    )
    out = tmp / "effective.yaml"
    code = rdc.main(
        ["--external", "s3://cfg-bucket/dev.yaml", "--config", str(config), "--out", str(out)]
    )
    assert code == 1
    assert not out.exists()
    assert "AccessDenied" in capsys.readouterr().err


def test_main_dry_run_prints_paths_and_writes_nothing(files, monkeypatch, capsys):
    tmp, config = files
    doc = b"environments:\n  dev:\n    alarm_email: ops@example.com\n"
    monkeypatch.setattr(boto3.session, "Session", lambda **_kw: _FakeSession(doc))
    before = sorted(p.name for p in tmp.iterdir())
    code = rdc.main(
        ["--external", "s3://cfg-bucket/dev.yaml", "--config", str(config), "--dry-run"]
    )
    assert code == 0
    assert sorted(p.name for p in tmp.iterdir()) == before
    printed = capsys.readouterr().out
    assert "would change: environments.dev.alarm_email" in printed
    assert "ops@example.com" not in printed


def test_effective_file_is_read_the_same_by_every_script(files, monkeypatch):
    """The prefix helper and the health check agree with the CDK app on the prefix."""
    tmp, config = files
    doc = b"environments:\n  dev:\n    resource_prefix: envp\n    aws_region: eu-west-1\n"
    monkeypatch.setattr(boto3.session, "Session", lambda **_kw: _FakeSession(doc))
    out = tmp / "effective.yaml"
    assert (
        rdc.main(
            ["--external", "s3://cfg-bucket/dev.yaml", "--config", str(config), "--out", str(out)]
        )
        == 0
    )
    monkeypatch.setenv("MEDIALAKE_DEPLOY_CONFIG", str(out))
    scripts = SCRIPT.parent
    for name, filename in (
        ("grp", "get-resource-prefix.py"),
        ("pdh", "post-deploy-health-check.py"),
    ):
        spec = importlib.util.spec_from_file_location(name, scripts / filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if name == "grp":
            assert module.resolve("dev") == "envp"
        else:
            assert module._configured_prefix() == "envp"
            assert module._configured_region("dev") == "eu-west-1"


def test_main_needs_out_unless_dry_run(files):
    _, config = files
    with pytest.raises(SystemExit):
        rdc.main(["--external", "s3://cfg-bucket/dev.yaml", "--config", str(config)])


def test_main_without_a_pointer_is_a_no_op(files, monkeypatch):
    tmp, config = files
    monkeypatch.delenv(rdc.URI_ENV, raising=False)
    out = tmp / "effective.yaml"
    assert rdc.main(["--config", str(config), "--out", str(out)]) == 0
    assert not out.exists()


def test_ssm_guard_fails_closed_on_access_denied():
    class _Session:
        def client(self, _service, **_kwargs):
            def get_parameter(_self, Name):  # noqa: N803 - boto3 keyword
                raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetParameter")

            return type("Ssm", (), {"get_parameter": get_parameter})()

    exists = rdc._aws_ssm_exists(_Session())
    with pytest.raises(ClientError):
        exists("/ml2/dev/source/revision", "us-east-1")
