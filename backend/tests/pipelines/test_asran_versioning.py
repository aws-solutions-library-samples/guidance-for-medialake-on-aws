"""Unit tests for As-Ran Versioning & Snapshot Foundation.

Covers:
- Provisioner.publish_state_machine_version → returns version ARN.
- Provisioner.create_or_update_state_machine_alias → create then move (idempotent).
- ResourceManifest persists sfn_version_arn / sfn_alias_arn round-trip.
- Deploy path threads the published version + alias ARNs onto the manifest.

The SFN version/alias APIs are not implemented by moto, so the provisioner
unit tests use a hand-rolled stub client. The deploy-path assertion runs
under the moto sandbox with the version/alias shim from ``_deploy_env``.
"""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError
from domain.resource_manifest import ResourceManifest
from infra.provisioner import PipelineProvisioner


class _StubSfn:
    """Minimal stub of the boto3 stepfunctions client for version/alias calls."""

    def __init__(self) -> None:
        self.versions: dict[str, int] = {}
        self.aliases: dict[str, list[dict[str, Any]]] = {}
        self.publish_calls: list[dict[str, Any]] = []
        self.update_alias_calls: list[dict[str, Any]] = []
        self.alias_exists_on_create = False

    def publish_state_machine_version(self, **kwargs: Any) -> dict[str, Any]:
        self.publish_calls.append(kwargs)
        arn = kwargs["stateMachineArn"]
        n = self.versions.get(arn, 0) + 1
        self.versions[arn] = n
        return {"stateMachineVersionArn": f"{arn}:{n}"}

    def create_state_machine_alias(
        self, name: str, routingConfiguration: list, **_kw: Any
    ) -> dict[str, Any]:
        if self.alias_exists_on_create:
            raise ClientError(
                {"Error": {"Code": "ConflictException", "Message": "exists"}},
                "CreateStateMachineAlias",
            )
        version_arn = routingConfiguration[0]["stateMachineVersionArn"]
        alias_arn = f"{version_arn.rsplit(':', 1)[0]}:{name}"
        self.aliases[alias_arn] = routingConfiguration
        return {"stateMachineAliasArn": alias_arn}

    def update_state_machine_alias(
        self, stateMachineAliasArn: str, routingConfiguration: list, **_kw: Any
    ) -> dict[str, Any]:
        self.update_alias_calls.append(
            {"arn": stateMachineAliasArn, "routing": routingConfiguration}
        )
        self.aliases[stateMachineAliasArn] = routingConfiguration
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}


def _provisioner_with(stub: _StubSfn) -> PipelineProvisioner:
    return PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="test",
        sfn_client=stub,
    )


BASE_ARN = "arn:aws:states:us-east-1:123456789012:stateMachine:mlake-test-pipeline-p1"


def test_publish_state_machine_version_returns_version_arn() -> None:
    stub = _StubSfn()
    prov = _provisioner_with(stub)

    v1 = prov.publish_state_machine_version(BASE_ARN, description="v1")
    v2 = prov.publish_state_machine_version(BASE_ARN, description="v2")

    assert v1 == f"{BASE_ARN}:1"
    assert v2 == f"{BASE_ARN}:2"
    assert stub.publish_calls[0]["description"] == "v1"


def test_create_alias_then_move_is_idempotent() -> None:
    stub = _StubSfn()
    prov = _provisioner_with(stub)
    v1 = prov.publish_state_machine_version(BASE_ARN)

    alias_arn = prov.create_or_update_state_machine_alias("test", v1)
    assert alias_arn == f"{BASE_ARN}:test"
    assert stub.aliases[alias_arn][0]["stateMachineVersionArn"] == v1

    # Second deploy: alias already exists → provisioner must move it, not fail.
    stub.alias_exists_on_create = True
    v2 = prov.publish_state_machine_version(BASE_ARN)
    alias_arn2 = prov.create_or_update_state_machine_alias("test", v2)

    assert alias_arn2 == alias_arn  # same alias ARN
    assert stub.update_alias_calls, "expected update_state_machine_alias to be called"
    assert stub.aliases[alias_arn][0]["stateMachineVersionArn"] == v2  # moved to v2


def test_create_alias_reraises_non_conflict_errors() -> None:
    stub = _StubSfn()
    prov = _provisioner_with(stub)
    v1 = prov.publish_state_machine_version(BASE_ARN)

    def _boom(**_kw: Any) -> dict[str, Any]:
        raise ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no"}},
            "CreateStateMachineAlias",
        )

    stub.create_state_machine_alias = _boom  # type: ignore[assignment]
    with pytest.raises(ClientError):
        prov.create_or_update_state_machine_alias("test", v1)


def test_manifest_round_trips_version_and_alias_arns() -> None:
    m = ResourceManifest(
        sfn_arn=BASE_ARN,
        sfn_version_arn=f"{BASE_ARN}:3",
        sfn_alias_arn=f"{BASE_ARN}:test",
    )
    restored = ResourceManifest.from_dict(m.to_dict())
    assert restored.sfn_version_arn == f"{BASE_ARN}:3"
    assert restored.sfn_alias_arn == f"{BASE_ARN}:test"


def test_manifest_from_dict_defaults_missing_version_fields() -> None:
    # Older manifests (greenfield note: no back-compat required, but from_dict
    # must not KeyError on legacy dicts still in flight during a deploy).
    legacy = {"sfn_arn": BASE_ARN}
    restored = ResourceManifest.from_dict(legacy)
    assert restored.sfn_version_arn == ""
    assert restored.sfn_alias_arn == ""


# ---------------------------------------------------------------------------
# Pin immutable per-node Lambda version ARNs
# ---------------------------------------------------------------------------

try:
    import io
    import zipfile

    import boto3
    from moto import mock_aws

    _HAS_MOTO = True
except ImportError:  # pragma: no cover
    _HAS_MOTO = False


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("handler.py", "def handler(event, context):\n    return {}\n")
    return buf.getvalue()


@pytest.mark.skipif(not _HAS_MOTO, reason="moto not installed")
def test_create_node_lambda_returns_qualified_version_arn() -> None:
    """Node Lambdas are pinned to an immutable version ARN.

    ``create_node_lambda`` must publish a version and return the *qualified*
    ARN (``…:function:{name}:{version}``) so the ASL invokes the exact code
    that was deployed, never ``$LATEST``.
    """
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig

    with mock_aws():
        iam = boto3.client("iam", region_name="us-east-1")
        role_arn = iam.create_role(RoleName="pipe-role", AssumeRolePolicyDocument="{}")["Role"][
            "Arn"
        ]
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="art")
        s3.put_object(Bucket="art", Key="node/handler.zip", Body=_zip_bytes())

        prov = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix="mlake",
            environment="test",
        )
        node = NodeConfig(
            instance_id="n1",
            node_type="send-email",
            alias="send_email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )

        arn = prov.create_node_lambda("pipe-1", node, role_arn, "s3://art/node/handler.zip")

        # Qualified ARN ends with a numeric version qualifier, not $LATEST.
        assert arn.split(":")[-1].isdigit()
        assert ":function:" in arn
        assert not arn.endswith("$LATEST")


@pytest.mark.skipif(not _HAS_MOTO, reason="moto not installed")
def test_pinned_lambda_arn_flows_into_generated_asl() -> None:
    """The qualified ARN returned by create_node_lambda is what the ASL pins.

    The SFN generator embeds ``lambda_arns[alias]`` verbatim, so pinning the
    version upstream means the state machine references the versioned ARN.
    """
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig
    from infra.sfn_generator import SfnDefinitionGenerator

    with mock_aws():
        iam = boto3.client("iam", region_name="us-east-1")
        role_arn = iam.create_role(RoleName="pipe-role", AssumeRolePolicyDocument="{}")["Role"][
            "Arn"
        ]
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="art")
        s3.put_object(Bucket="art", Key="node/handler.zip", Body=_zip_bytes())

        prov = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix="mlake",
            environment="test",
        )
        node = NodeConfig(
            instance_id="n1",
            node_type="send-email",
            alias="send_email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        qualified = prov.create_node_lambda("pipe-1", node, role_arn, "s3://art/node/handler.zip")

        asl = SfnDefinitionGenerator().generate(
            [node], [], _min_settings(), lambda_arns={node.alias: qualified}
        )
        blob = str(asl)
        assert qualified in blob
        assert qualified.split(":")[-1].isdigit()


def _min_settings() -> Any:
    from domain.models import PipelineSettings

    return PipelineSettings()


# ---------------------------------------------------------------------------
# Persist as-ran identity on the execution record
# ---------------------------------------------------------------------------


def test_execution_record_round_trips_as_ran_version_identity() -> None:
    """Sfn_version_arn / sfn_alias_arn survive DDB item
    serialization so replay/re-run can resolve the exact definition that ran."""
    from domain.models import Execution, ExecutionStatus
    from infra.repositories import _execution_from_item, _execution_to_item

    version_arn = f"{BASE_ARN}:7"
    alias_arn = f"{BASE_ARN}:production"
    execution = Execution(
        execution_id="exec-1",
        tenant_id="t-1",
        pipeline_id="pipe-1",
        pipeline_name="My Pipeline",
        status=ExecutionStatus.RUNNING,
        state_machine_arn=BASE_ARN,
        sfn_version_arn=version_arn,
        sfn_alias_arn=alias_arn,
        start_time="2026-07-05T00:00:00Z",
    )

    item = _execution_to_item("t-1", execution)
    assert item["sfn_version_arn"] == version_arn
    assert item["sfn_alias_arn"] == alias_arn

    restored = _execution_from_item(item)
    assert restored.sfn_version_arn == version_arn
    assert restored.sfn_alias_arn == alias_arn


def test_execution_item_omits_empty_as_ran_fields() -> None:
    """A legacy/aliasless run (no version ARN) must not write empty attrs."""
    from domain.models import Execution, ExecutionStatus
    from infra.repositories import _execution_to_item

    execution = Execution(
        execution_id="exec-2",
        tenant_id="t-1",
        pipeline_id="pipe-1",
        pipeline_name="P",
        status=ExecutionStatus.RUNNING,
        state_machine_arn=BASE_ARN,
        start_time="2026-07-05T00:00:00Z",
    )
    item = _execution_to_item("t-1", execution)
    assert "sfn_version_arn" not in item
    assert "sfn_alias_arn" not in item


# ---------------------------------------------------------------------------
# Prune unreferenced versions / artifacts
# ---------------------------------------------------------------------------


class _StubSfnPrune:
    """Stub SFN client for version-prune tests (moto lacks list/delete)."""

    def __init__(self, count: int) -> None:
        self._count = count
        self.deleted: list[str] = []

    def list_state_machine_versions(self, stateMachineArn: str, **_kw: Any) -> dict[str, Any]:  # noqa: N803
        return {
            "stateMachineVersions": [
                {"stateMachineVersionArn": f"{stateMachineArn}:{i}"}
                for i in range(self._count, 0, -1)
            ]
        }

    def delete_state_machine_version(self, stateMachineVersionArn: str, **_kw: Any) -> dict:  # noqa: N803
        self.deleted.append(stateMachineVersionArn)
        return {}


def test_prune_state_machine_versions_keeps_recent_and_referenced() -> None:
    """Prune deletes old versions, protecting the recent
    safety window and any explicitly-referenced version."""
    stub = _StubSfnPrune(count=10)
    prov = PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="test",
        sfn_client=stub,
    )
    # Reference version :2 (e.g. an in-flight run) — must survive despite being old.
    deleted = prov.prune_state_machine_versions(
        BASE_ARN, keep_version_arns={f"{BASE_ARN}:2"}, keep_recent=5
    )
    # Versions 10..6 kept by the recent window; :2 kept by reference;
    # :5, :4, :3, :1 deleted.
    assert f"{BASE_ARN}:2" not in deleted
    for keep in range(6, 11):
        assert f"{BASE_ARN}:{keep}" not in deleted
    assert set(deleted) == {f"{BASE_ARN}:{i}" for i in (5, 4, 3, 1)}


# ---------------------------------------------------------------------------
# As-ran graph snapshot (deploy writes it; endpoint serves it)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_MOTO, reason="moto not installed")
def test_pipeline_version_snapshot_round_trips() -> None:
    """create_version → get_version returns the stored graph snapshot."""
    from infra.repositories import PipelineRepository

    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="pipes",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        repo = PipelineRepository("pipes")
        snap = {"configuration": {"nodes": [{"instance_id": "n1"}], "edges": [], "settings": {}}}
        repo.create_version("t-1", "pipe-1", 3, snap)

        got = repo.get_version("t-1", "pipe-1", 3)
        assert got is not None
        import json as _json

        restored = _json.loads(got["snapshot"])
        assert restored["configuration"]["nodes"][0]["instance_id"] == "n1"
        # Missing version → None.
        assert repo.get_version("t-1", "pipe-1", 99) is None


@pytest.mark.skipif(not _HAS_MOTO, reason="moto not installed")
def test_prune_lambda_versions_keeps_recent() -> None:
    """Old Lambda versions are deleted beyond the safety
    window; $LATEST and the recent versions survive."""
    with mock_aws():
        iam = boto3.client("iam", region_name="us-east-1")
        role_arn = iam.create_role(RoleName="r", AssumeRolePolicyDocument="{}")["Role"]["Arn"]
        lam = boto3.client("lambda", region_name="us-east-1")
        lam.create_function(
            FunctionName="fn",
            Runtime="python3.13",
            Role=role_arn,
            Handler="handler.handler",
            Code={"ZipFile": _zip_bytes()},
        )
        # Publish 6 versions (1..6).
        for _ in range(6):
            lam.update_function_configuration(FunctionName="fn", Description=str(_))
            lam.get_waiter("function_updated_v2").wait(FunctionName="fn")
            lam.publish_version(FunctionName="fn")

        prov = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix="mlake",
            environment="test",
        )
        deleted = prov.prune_lambda_versions("fn", keep_recent=3)

        remaining = {
            v["Version"] for v in lam.list_versions_by_function(FunctionName="fn")["Versions"]
        }
        # $LATEST always survives; only the 3 most-recent numbered versions kept.
        assert "$LATEST" in remaining
        numbered = sorted(int(v) for v in remaining if v != "$LATEST")
        assert numbered == [4, 5, 6]
        assert set(deleted) == {"1", "2", "3"}
