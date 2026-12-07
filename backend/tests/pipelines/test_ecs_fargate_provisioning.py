"""Tests for the ecs_fargate node provisioning path.

Covers the three seams the pattern adds to the deploy worker:

* ``PipelineProvisioner.create_node_task_definition`` — the Fargate analogue
  of ``create_node_lambda`` (family naming, sizing snap, identity env,
  ARM64/awsvpc shape, unconfigured-tier failure);
* ``PipelineProvisioner._delete_lambda`` routing task-definition ARNs to
  DeregisterTaskDefinition (the uniform teardown entrypoint);
* ``provision_lambdas_parallel`` routing ecs_fargate nodes to the task-def
  call instead of CreateFunction, and skipping env pushes for them;
* the handler's dispatcher-ARN overlay helpers.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.incremental import ResourceDiff
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from infra.provisioner import PipelineProvisioner
from infra.resource_tracker import ResourceTracker

from shared_utilities.resource_naming import build_ecs_task_family_name

try:
    from _provision_lambdas_parallel import provision_lambdas_parallel
except ImportError:
    from pipelines.workers.deploy_pipeline._provision_lambdas_parallel import (
        provision_lambdas_parallel,
    )

PIPELINE_ID = "dc3840c9-2222-3333-4444-555555555555"
IMAGE_URI = "123.dkr.ecr.us-east-1.amazonaws.com/mlake-dev-pipeline-nodes@sha256:abc123"
TASK_DEF_ARN = (
    "arn:aws:ecs:us-east-1:123456789012:task-definition/mlake-dev-pipe-dc3840c9-stem_proxy:3"
)
#: The PER-PIPELINE role a container runs as — NOT a shared cluster role. The
#: derived bucket denies writers that neither carry a TenantId principal tag nor
#: are named ``pipe-role-*``; a shared role is neither, which a live run proved
#: by failing with "explicit deny in a resource-based policy" after a successful
#: transcode. Reusing the pipeline's own role also gives a container node
#: exactly the permissions its Lambda equivalent has.
PIPE_ROLE_ARN = "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-dc3840c9"


def _make_node(
    instance_id: str = "n_stem",
    node_type: str = "audio-proxy",
    alias: str = "stem_proxy",
    execution_pattern: ExecutionPattern = ExecutionPattern.ECS_FARGATE,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=execution_pattern,
        configuration={},
    )


def _make_provisioner(**overrides) -> PipelineProvisioner:
    defaults = {
        "region": "us-east-1",
        "account_id": "123456789012",
        "sfn_client": MagicMock(),
        "lambda_client": MagicMock(),
        "iam_client": MagicMock(),
        "sqs_client": MagicMock(),
        "events_client": MagicMock(),
        "s3_client": MagicMock(),
        "logs_client": MagicMock(),
        "ecs_client": MagicMock(),
        "permissions_boundary_arn": "arn:aws:iam::123456789012:policy/boundary",
        "resource_prefix": "mlake",
        "environment": "dev",
        "ecs_execution_role_arn": "arn:aws:iam::123456789012:role/mlake-dev-node-exec",
        "ecs_node_log_group": "/mlake/dev/ecs-nodes",
    }
    defaults.update(overrides)
    provisioner = PipelineProvisioner(**defaults)
    if isinstance(provisioner._ecs, MagicMock):
        provisioner._ecs.register_task_definition.return_value = {
            "taskDefinition": {"taskDefinitionArn": TASK_DEF_ARN}
        }
    return provisioner


# ---------------------------------------------------------------------------
# create_node_task_definition
# ---------------------------------------------------------------------------


class TestCreateNodeTaskDefinition:
    def test_registers_expected_shape(self):
        provisioner = _make_provisioner()
        arn = provisioner.create_node_task_definition(
            PIPELINE_ID,
            _make_node(),
            IMAGE_URI,
            task_role_arn=PIPE_ROLE_ARN,
            memory_mb=4096,
            extra_env={"PLATFORM_API_BASE_URL": "https://api.example.com"},
        )
        assert arn == TASK_DEF_ARN
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        assert kwargs["family"] == build_ecs_task_family_name(
            "mlake", "dev", "pipe", PIPELINE_ID[:8], "stem_proxy"
        )
        assert kwargs["requiresCompatibilities"] == ["FARGATE"]
        assert kwargs["networkMode"] == "awsvpc"
        assert kwargs["runtimePlatform"]["cpuArchitecture"] == "ARM64"
        assert kwargs["taskRoleArn"] == PIPE_ROLE_ARN
        assert kwargs["executionRoleArn"].endswith("mlake-dev-node-exec")

        container = kwargs["containerDefinitions"][0]
        # The dispatcher's containerOverrides target this exact name.
        assert container["name"] == "node"
        assert container["image"] == IMAGE_URI
        env = {e["name"]: e["value"] for e in container["environment"]}
        assert env["PIPELINE_ID"] == PIPELINE_ID
        assert env["NODE_INSTANCE_ID"] == "n_stem"
        assert env["NODE_TYPE"] == "audio-proxy"
        assert env["NODE_ALIAS"] == "stem_proxy"
        assert env["AWS_LAMBDA_LOG_GROUP_NAME"] == "/mlake/dev/ecs-nodes"
        assert env["PLATFORM_API_BASE_URL"] == "https://api.example.com"
        assert container["logConfiguration"]["options"]["awslogs-group"] == "/mlake/dev/ecs-nodes"

    def test_default_platform_is_arm64_with_no_ephemeral_override(self):
        """No architecture / disk declared → arm64 and Fargate's 20 GiB default."""
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID, _make_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        assert kwargs["runtimePlatform"] == {
            "cpuArchitecture": "ARM64",
            "operatingSystemFamily": "LINUX",
        }
        assert "ephemeralStorage" not in kwargs

    @pytest.mark.parametrize("declared", ["x86_64", "X86_64", "amd64", "x86-64"])
    def test_x86_image_registers_x86_platform(self, declared: str):
        """An x86-only image (red-raw-mezzanine / REDline) must not be pinned ARM64.

        The architecture comes from the image build's SSM parameter; a mismatch
        is a container that never starts, so the mapping is exact and aliases
        are normalised the same way the Lambda path does.
        """
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID,
            _make_node(node_type="red-raw-mezzanine", alias="red_mezzanine"),
            IMAGE_URI,
            task_role_arn=PIPE_ROLE_ARN,
            architecture=declared,
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        assert kwargs["runtimePlatform"]["cpuArchitecture"] == "X86_64"

    def test_unknown_architecture_is_rejected_before_the_api_call(self):
        provisioner = _make_provisioner()
        with pytest.raises(ValueError):
            provisioner.create_node_task_definition(
                PIPELINE_ID,
                _make_node(),
                IMAGE_URI,
                task_role_arn=PIPE_ROLE_ARN,
                architecture="riscv",
            )
        provisioner._ecs.register_task_definition.assert_not_called()

    @pytest.mark.parametrize(
        ("declared_gb", "expected"),
        [
            (None, None),
            (20, None),  # platform default band — the API rejects sizeInGiB < 21
            (21, {"sizeInGiB": 21}),
            (200, {"sizeInGiB": 200}),
            (500, {"sizeInGiB": 200}),  # clamped, not a failed deploy
        ],
    )
    def test_ephemeral_storage_gb(self, declared_gb, expected):
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID,
            _make_node(),
            IMAGE_URI,
            task_role_arn=PIPE_ROLE_ARN,
            ephemeral_storage_gb=declared_gb,
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        assert kwargs.get("ephemeralStorage") == expected

    def test_task_definition_carries_its_billed_sizing(self):
        """Without these the step reports NO compute cost at all.

        Verified live: a succeeded 19-minute stem extraction carried no
        metered_units, because the middleware's Lambda meter suppresses itself
        when AWS_LAMBDA_FUNCTION_MEMORY_SIZE is absent rather than guessing —
        making the most expensive tier look free.
        """
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID, _make_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN, memory_mb=4096
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        env = {e["name"]: e["value"] for e in kwargs["containerDefinitions"][0]["environment"]}
        # Task-level cpu is in CPU units; the meter needs vCPU.
        assert env["NODE_FARGATE_VCPU"] == str(int(kwargs["cpu"]) / 1024.0)
        assert env["NODE_FARGATE_MEMORY_MB"] == kwargs["memory"]

    def test_lambda_memory_var_is_never_injected(self):
        """Setting it would price Fargate against the Lambda price book.

        That shortcut is available and wrong: the middleware would happily emit
        aws-lambda GB-seconds for a container, producing a confident wrong
        number instead of routing to the Fargate rates.
        """
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID, _make_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN, memory_mb=4096
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        env = {e["name"]: e["value"] for e in kwargs["containerDefinitions"][0]["environment"]}
        assert "AWS_LAMBDA_FUNCTION_MEMORY_SIZE" not in env

    def test_heavy_profile_snaps_to_four_vcpu(self):
        provisioner = _make_provisioner()
        provisioner.create_node_task_definition(
            PIPELINE_ID, _make_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN, memory_mb=4096
        )
        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        # 4096 MB Lambda ≈ 2.3 vCPU → 4096-unit tier is the first with cpu >=
        # the implied 2370 units; memory clamps UP to that tier's floor. Named
        # for four vCPU deliberately: the 2048-unit tier is below the implied
        # requirement, so HEAVY cannot land on two.
        assert (kwargs["cpu"], kwargs["memory"]) == ("4096", "8192")

    @pytest.mark.parametrize(
        ("memory_mb", "expected_cpu"),
        [(512, "512"), (1769, "1024"), (3538, "2048"), (10240, "8192")],
    )
    def test_sizing_tiers(self, memory_mb: int, expected_cpu: str):
        cpu, memory = PipelineProvisioner._fargate_sizing(memory_mb)
        assert cpu == expected_cpu
        # Two independent lower bounds, both of which a sizing regression could
        # break. The previous form compared memory against
        # min(memory_mb, memory), which is <= memory by construction and so
        # could never fail.
        tier_floor = next(
            mem_min
            for tier_cpu, mem_min, _ in PipelineProvisioner._FARGATE_CPU_TIERS
            if str(tier_cpu) == expected_cpu
        )
        assert int(memory) >= tier_floor, "below the chosen tier's valid memory floor"
        assert int(memory) >= memory_mb, "less memory than the profile asked for"
        assert int(memory) % 1024 == 0

    def test_missing_image_raises(self):
        provisioner = _make_provisioner()
        with pytest.raises(ValueError, match="image_uri"):
            provisioner.create_node_task_definition(
                PIPELINE_ID, _make_node(), "", task_role_arn=PIPE_ROLE_ARN
            )

    def test_unconfigured_tier_raises_clearly(self):
        provisioner = _make_provisioner(ecs_execution_role_arn=None, ecs_node_log_group=None)
        with pytest.raises(ValueError, match="ECS node tier is not configured"):
            provisioner.create_node_task_definition(
                PIPELINE_ID, _make_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN
            )


# ---------------------------------------------------------------------------
# _delete_lambda routing
# ---------------------------------------------------------------------------


class TestDeleteRouting:
    def test_task_definition_arn_is_deregistered_not_lambda_deleted(self):
        provisioner = _make_provisioner()
        provisioner._delete_lambda(TASK_DEF_ARN)
        provisioner._ecs.deregister_task_definition.assert_called_once_with(
            taskDefinition=TASK_DEF_ARN
        )
        provisioner._lambda.delete_function.assert_not_called()

    def test_lambda_arn_still_deletes_function(self):
        provisioner = _make_provisioner()
        fn_arn = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-x-y:1"
        provisioner._delete_lambda(fn_arn)
        # The qualifier is dropped: a qualified ARN would delete only version 1.
        provisioner._lambda.delete_function.assert_called_once_with(
            FunctionName="arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-x-y"
        )
        provisioner._ecs.deregister_task_definition.assert_not_called()

    def test_already_inactive_task_definition_is_ignored(self):
        provisioner = _make_provisioner()
        provisioner._ecs.deregister_task_definition.side_effect = ClientError(
            {"Error": {"Code": "ClientException", "Message": "task definition is INACTIVE"}},
            "DeregisterTaskDefinition",
        )
        provisioner._delete_lambda(TASK_DEF_ARN)  # must not raise


# ---------------------------------------------------------------------------
# provision_lambdas_parallel routing
# ---------------------------------------------------------------------------


def _node_definitions() -> dict:
    return {
        "audio-proxy": {
            "runtime": "python3.13",
            "packaging": "container",
            "execution_pattern": "ecs_fargate",
            "image_uri": IMAGE_URI,
            "memory_mb": 4096,
            "timeout_s": 300,
            "ephemeral_storage_mb": 10240,
            "artifact_s3_uri": "",
        }
    }


class TestParallelRouting:
    def test_create_routes_to_task_definition(self):
        provisioner = _make_provisioner()
        node = _make_node()
        diff = ResourceDiff(lambdas_to_create=[node])

        arns = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:abc"),
            tracker=ResourceTracker(),
            pipeline_id=PIPELINE_ID,
            node_definitions=_node_definitions(),
            service_env={"PLATFORM_API_BASE_URL": "https://api.example.com"},
        )

        assert arns == {"stem_proxy": TASK_DEF_ARN}
        provisioner._ecs.register_task_definition.assert_called_once()
        provisioner._lambda.create_function.assert_not_called()

    def test_create_threads_architecture_and_ephemeral_disk_from_the_definition(self):
        """An x86 node with a 200 GiB disk (red-raw-mezzanine) reaches RegisterTaskDefinition intact."""
        provisioner = _make_provisioner()
        node = _make_node(node_type="red-raw-mezzanine", alias="red_mezzanine")
        diff = ResourceDiff(lambdas_to_create=[node])
        node_definitions = {
            "red-raw-mezzanine": {
                **_node_definitions()["audio-proxy"],
                "architecture": "x86_64",
                "ephemeral_storage_gb": 200,
            }
        }

        provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:abc"),
            tracker=ResourceTracker(),
            pipeline_id=PIPELINE_ID,
            node_definitions=node_definitions,
        )

        kwargs = provisioner._ecs.register_task_definition.call_args.kwargs
        assert kwargs["runtimePlatform"]["cpuArchitecture"] == "X86_64"
        assert kwargs["ephemeralStorage"] == {"sizeInGiB": 200}

    def test_update_code_routes_to_new_revision(self):
        provisioner = _make_provisioner()
        node = _make_node()
        diff = ResourceDiff(lambdas_to_update_code={node.instance_id: ""})

        arns = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:def"),
            tracker=ResourceTracker(),
            pipeline_id=PIPELINE_ID,
            node_definitions=_node_definitions(),
        )

        assert arns == {"stem_proxy": TASK_DEF_ARN}
        provisioner._ecs.register_task_definition.assert_called_once()
        provisioner._lambda.update_function_code.assert_not_called()

    def test_update_config_is_skipped_for_ecs_nodes(self):
        provisioner = _make_provisioner()
        node = _make_node()
        diff = ResourceDiff(lambdas_to_update_config={node.instance_id: {"SOME_ENV": "x"}})

        arns = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:abc"),
            tracker=ResourceTracker(),
            pipeline_id=PIPELINE_ID,
            node_definitions=_node_definitions(),
        )

        assert arns == {}
        provisioner._lambda.update_function_configuration.assert_not_called()
        provisioner._ecs.register_task_definition.assert_not_called()

    def test_rollback_deregisters_created_task_definition(self):
        provisioner = _make_provisioner()
        node = _make_node()
        diff = ResourceDiff(lambdas_to_create=[node])
        tracker = ResourceTracker()

        provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:abc"),
            tracker=tracker,
            pipeline_id=PIPELINE_ID,
            node_definitions=_node_definitions(),
        )
        tracker.rollback_all()
        provisioner._ecs.deregister_task_definition.assert_called_once_with(
            taskDefinition=TASK_DEF_ARN
        )


# ---------------------------------------------------------------------------
# Handler overlay helpers
# ---------------------------------------------------------------------------


class TestDispatcherOverlay:
    def test_overlay_replaces_only_ecs_aliases(self, monkeypatch):
        import pipelines.workers.deploy_pipeline.handler as h

        monkeypatch.setattr(h, "ECS_DISPATCHER_FN_ARN", "arn:aws:lambda:us-east-1:1:function:disp")
        arns = {
            "stem_proxy": TASK_DEF_ARN,
            "register_stem": "arn:aws:lambda:us-east-1:1:function:reg:1",
        }
        overlaid = h._overlay_dispatcher_arns(arns, {"stem_proxy"})
        assert overlaid["stem_proxy"] == "arn:aws:lambda:us-east-1:1:function:disp"
        assert overlaid["register_stem"] == arns["register_stem"]
        # Input map untouched (the manifest still records the task-def ARN).
        assert arns["stem_proxy"] == TASK_DEF_ARN

    def test_ecs_aliases_come_from_catalog_not_canvas(self):
        import pipelines.workers.deploy_pipeline.handler as h

        # Canvas persists execution_pattern="lambda"; the catalog definition is
        # what decides.
        node = _make_node(execution_pattern=ExecutionPattern.LAMBDA)
        aliases = h._ecs_fargate_aliases([node], _node_definitions())
        assert aliases == {"stem_proxy"}

    def test_register_runtime_resources_registers_task_definition(self, monkeypatch):
        import pipelines.workers.deploy_pipeline.handler as h

        registered = []

        class _FakeRegistry:
            def __init__(self, **_kw):
                pass

            def register(self, **kw):
                registered.append(kw)

        import shared_utilities.runtime_registry as rr

        monkeypatch.setattr(h, "PIPELINES_TABLE", "pipelines-table", raising=False)
        monkeypatch.setattr(rr, "RuntimeResourceRegistry", _FakeRegistry)

        h._register_runtime_resources(
            tenant_id="t-1",
            pipeline_id=PIPELINE_ID,
            role_arn="",
            sfn_arn="",
            lambda_arns={"stem_proxy": TASK_DEF_ARN},
            trigger_resources=None,
            user_id="u-1",
        )
        types = [(r["resource_type"].value, r["physical_id"]) for r in registered]
        assert (
            "ecs_task_definition",
            "mlake-dev-pipe-dc3840c9-stem_proxy:3",
        ) in types
        # No phantom per-node Lambda log group for an ECS node.
        assert not any(t == "log_group" for t, _ in types)


# ---------------------------------------------------------------------------
# The tier is read off the PINNED version, not the newest one
# ---------------------------------------------------------------------------


def _ddb(value):
    """Plain value -> DynamoDB typed value (just the shapes these rows use)."""
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, str):
        return {"S": value}
    if isinstance(value, int):
        return {"N": str(value)}
    raise TypeError(value)


class _FakeNodesTable:
    """``batch_get_item`` over a fixed set of Nodes-table rows, keyed by SK."""

    def __init__(self, rows: dict[str, dict]):
        self._rows = rows
        self.requested: list[str] = []

    def batch_get_item(self, RequestItems):  # noqa: N803 — boto3's keyword
        ((table, req),) = RequestItems.items()
        found = []
        for key in req["Keys"]:
            sk = key["SK"]["S"]
            self.requested.append(sk)
            if sk in self._rows:
                found.append({k: _ddb(v) for k, v in self._rows[sk].items()})
        return {"Responses": {table: found}}


#: audio-normalize as the catalog holds it once 2.0.0 is published: the summary
#: row mirrors the NEWEST version (Fargate) while 1.1.0 is a Lambda image.
_AUDIO_NORMALIZE_ROWS = {
    "NODE#audio-normalize": {
        "node_id": "audio-normalize",
        "entity_type": "NodeDefinition",
        "latest_version": "2.0.0",
        "execution_pattern": "ecs_fargate",
        "lambda_profile": "HEAVY",
    },
    "NODE#audio-normalize#VERSION#1.1.0": {
        "node_id": "audio-normalize",
        "entity_type": "NodeVersion",
        "version": "1.1.0",
        "execution_pattern": "lambda",
    },
    "NODE#audio-normalize#VERSION#2.0.0": {
        "node_id": "audio-normalize",
        "entity_type": "NodeVersion",
        "version": "2.0.0",
        "execution_pattern": "ecs_fargate",
    },
    # A version row seeded before execution_pattern was copied onto it.
    "NODE#audio-normalize#VERSION#1.0.0": {
        "node_id": "audio-normalize",
        "entity_type": "NodeVersion",
        "version": "1.0.0",
    },
}


class TestTierComesFromThePinnedVersion:
    """Publishing a version on a new tier must not move pipelines pinned to an
    older one. Live on a dev deployment, audio-normalize 2.0.0 (Fargate) made
    every redeploy of a pipeline pinned to 1.1.0 register its Lambda image as a
    Fargate task, which then waited for an invocation until the heartbeat
    timed out."""

    @pytest.fixture
    def nodes_table(self, monkeypatch):
        import boto3

        table = _FakeNodesTable(_AUDIO_NORMALIZE_ROWS)
        monkeypatch.setenv("NODES_TABLE", "nodes-table")
        monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: table)
        return table

    def _fetch(self, version: str | None) -> dict:
        import pipelines.workers.deploy_pipeline.handler as h

        pins = {"audio-normalize": version} if version else {}
        return h._batch_fetch_node_versions({"audio-normalize"}, pins)

    def test_a_pipeline_pinned_to_the_lambda_version_stays_on_lambda(self, nodes_table):
        import pipelines.workers.deploy_pipeline.handler as h

        defs = self._fetch("1.1.0")
        assert "NODE#audio-normalize#VERSION#1.1.0" in nodes_table.requested
        assert defs["audio-normalize"]["execution_pattern"] == "lambda"
        node = _make_node(
            node_type="audio-normalize",
            alias="audio_normalize",
            execution_pattern=ExecutionPattern.LAMBDA,
        )
        assert h._ecs_fargate_aliases([node], defs) == set()

    def test_a_pipeline_pinned_to_the_fargate_version_runs_on_fargate(self, nodes_table):
        assert self._fetch("2.0.0")["audio-normalize"]["execution_pattern"] == "ecs_fargate"

    def test_an_unpinned_node_takes_the_newest_versions_tier(self, nodes_table):
        assert self._fetch(None)["audio-normalize"]["execution_pattern"] == "ecs_fargate"

    def test_a_version_row_without_a_tier_falls_back_to_the_summary(self, nodes_table):
        assert self._fetch("1.0.0")["audio-normalize"]["execution_pattern"] == "ecs_fargate"


class TestReuseEligibilityComesFromThePinnedVersion:
    """``allow_reuse`` lives on the version row only. Read off the summary row it was
    always absent, so no step was ever reusable (seen live in a dev account)."""

    _ROWS = {
        "NODE#subtitle-parse": {
            "node_id": "subtitle-parse",
            "entity_type": "NodeDefinition",
            "latest_version": "2.1.0",
        },
        "NODE#subtitle-parse#VERSION#2.1.0": {
            "node_id": "subtitle-parse",
            "entity_type": "NodeVersion",
            "version": "2.1.0",
            "allow_reuse": True,
        },
        "NODE#subtitle-parse#VERSION#2.0.1": {
            "node_id": "subtitle-parse",
            "entity_type": "NodeVersion",
            "version": "2.0.1",
            "allow_reuse": False,
        },
    }

    @pytest.fixture
    def fetch(self, monkeypatch):
        import boto3

        import pipelines.workers.deploy_pipeline.handler as h

        monkeypatch.setenv("NODES_TABLE", "nodes-table")
        monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: _FakeNodesTable(self._ROWS))
        return lambda v: h._batch_fetch_node_versions({"subtitle-parse"}, {"subtitle-parse": v})

    def test_the_deterministic_version_is_reusable(self, fetch) -> None:
        assert fetch("2.1.0")["subtitle-parse"]["reuse"]["allow_reuse"] is True

    def test_the_non_deterministic_version_is_not(self, fetch) -> None:
        assert fetch("2.0.1")["subtitle-parse"]["reuse"]["allow_reuse"] is False


# ---------------------------------------------------------------------------
# A node whose tier changed is replaced, not left "unchanged"
# ---------------------------------------------------------------------------

_FN_ARN = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-x-audio_normalize:4"


def _tier_diff(existing_arn: str, pattern: ExecutionPattern):
    from domain.incremental import compute_config_hash, compute_resource_diff
    from domain.resource_manifest import LambdaResourceEntry, ResourceManifest

    node = _make_node(
        instance_id="n_normalize",
        node_type="audio-normalize",
        alias="audio_normalize",
        execution_pattern=pattern,
    )
    manifest = ResourceManifest(iam_role_arn=PIPE_ROLE_ARN, sfn_arn="arn:aws:states:::sm/x")
    # Same image digest and config as desired: only the tier differs.
    manifest.lambdas[node.instance_id] = LambdaResourceEntry(
        arn=existing_arn,
        node_instance_id=node.instance_id,
        node_type=node.node_type,
        version="1.1.0",
        code_sha256="sha256:dc78",
        config_hash=compute_config_hash(node.configuration),
    )
    return node, compute_resource_diff(
        manifest,
        [node],
        [],
        artifact_resolver=lambda _nt: ("", "sha256:dc78"),
        env_builder=lambda _n: {},
        sfn_hash=lambda _nodes, _edges, arns: json.dumps(sorted(arns.items())),
        trigger_pattern_hash=lambda _n: "",
    )


class TestTierDriftIsReplaced:
    """A deploy that bound a Lambda node as a Fargate task left it there: with
    the same digest and config the diff called the node unchanged, so the next
    redeploy compiled a Lambda invoke of the task-definition ARN."""

    def test_a_lambda_node_held_as_a_task_definition_is_recreated_as_a_lambda(self):
        node, diff = _tier_diff(TASK_DEF_ARN, ExecutionPattern.LAMBDA)
        assert [n.instance_id for n in diff.lambdas_to_create] == [node.instance_id]
        assert diff.lambdas_to_delete == {node.instance_id: TASK_DEF_ARN}
        assert node.instance_id not in diff.lambdas_unchanged
        assert diff.sfn_needs_update is True

    def test_a_fargate_node_held_as_a_lambda_is_recreated_as_a_task(self):
        node, diff = _tier_diff(_FN_ARN, ExecutionPattern.ECS_FARGATE)
        assert [n.instance_id for n in diff.lambdas_to_create] == [node.instance_id]
        assert diff.lambdas_to_delete == {node.instance_id: _FN_ARN}

    def test_a_node_on_its_own_tier_is_unchanged(self):
        node, diff = _tier_diff(TASK_DEF_ARN, ExecutionPattern.ECS_FARGATE)
        assert diff.lambdas_unchanged == {node.instance_id: TASK_DEF_ARN}
        assert diff.lambdas_to_create == [] and diff.lambdas_to_delete == {}

    def test_a_task_token_node_is_on_the_lambda_tier(self):
        node, diff = _tier_diff(_FN_ARN, ExecutionPattern.TASK_TOKEN)
        assert diff.lambdas_unchanged == {node.instance_id: _FN_ARN}


class TestPerPipelineRoleIsAssumableByEcs:
    """The per-pipeline role must trust ecs-tasks, or RunTask cannot start.

    A container runs AS the pipeline's role — the only identity the derived
    bucket's tenant-isolation policy accepts (it denies writers that neither
    carry a ``TenantId`` tag nor match ``pipe-role-*``). That role was
    originally trusted only by lambda + states, so without this the task fails
    to launch with an assume-role error, one layer earlier than the bucket
    denial that motivated the change.
    """

    def test_trust_policy_includes_ecs_tasks(self):
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": PIPE_ROLE_ARN, "RoleId": "AROATEST"}
        }
        provisioner.create_iam_role(
            PIPELINE_ID, tenant_id="t-1", node_types={"audio-proxy"}, state=None
        )

        kwargs = provisioner._iam.create_role.call_args.kwargs
        trust = json.loads(kwargs["AssumeRolePolicyDocument"])
        services = trust["Statement"][0]["Principal"]["Service"]
        services = services if isinstance(services, list) else [services]
        assert "ecs-tasks.amazonaws.com" in services
        # The original two must survive — node Lambdas and the state machine
        # still assume this same role.
        assert "lambda.amazonaws.com" in services
        assert "states.amazonaws.com" in services


class TestExistingRoleTrustIsRefreshed:
    """A redeploy must update the trust policy of an EXISTING pipeline role.

    ``CreateRole`` is the only call that applies a trust policy, so before this
    an already-deployed pipeline kept the principals it was created with. Adding
    ``ecs-tasks.amazonaws.com`` to the document therefore had no effect on any
    existing pipeline, and RunTask failed with "ECS was unable to assume the
    role ... verify that the role being passed has the proper trust
    relationship" — with a correct task definition and a correct role, failing
    on the one document nothing refreshed. Reproduced live before the fix.
    """

    def test_redeploy_updates_the_assume_role_policy(self):
        from botocore.exceptions import ClientError

        provisioner = _make_provisioner()
        provisioner._iam.create_role.side_effect = ClientError(
            {"Error": {"Code": "EntityAlreadyExists", "Message": "exists"}}, "CreateRole"
        )
        provisioner._iam.get_role.return_value = {"Role": {"Arn": PIPE_ROLE_ARN}}

        provisioner.create_iam_role(
            PIPELINE_ID, tenant_id="t-1", node_types={"audio-proxy"}, state=None
        )

        provisioner._iam.update_assume_role_policy.assert_called_once()
        kwargs = provisioner._iam.update_assume_role_policy.call_args.kwargs
        trust = json.loads(kwargs["PolicyDocument"])
        services = trust["Statement"][0]["Principal"]["Service"]
        assert "ecs-tasks.amazonaws.com" in services

    def test_new_role_does_not_need_the_extra_call(self):
        """A fresh role gets the trust policy from CreateRole itself."""
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": PIPE_ROLE_ARN, "RoleId": "AROATEST"}
        }
        provisioner.create_iam_role(
            PIPELINE_ID, tenant_id="t-1", node_types={"audio-proxy"}, state=None
        )
        provisioner._iam.update_assume_role_policy.assert_not_called()


# ---------------------------------------------------------------------------
# AWS Batch GPU tier — create_node_job_definition
# ---------------------------------------------------------------------------

JOB_DEF_ARN = (
    "arn:aws:batch:us-east-1:123456789012:job-definition/mlake-dev-pipe-dc3840c9-red_mezzanine:2"
)


def _make_batch_provisioner(**overrides) -> PipelineProvisioner:
    batch = MagicMock()
    batch.register_job_definition.return_value = {
        "jobDefinitionArn": JOB_DEF_ARN,
        "jobDefinitionName": "mlake-dev-pipe-dc3840c9-red_mezzanine",
        "revision": 2,
    }
    provisioner = _make_provisioner(
        batch_client=batch,
        batch_job_queue_arn="arn:aws:batch:us-east-1:123456789012:job-queue/mlake-dev-pipeline-node-gpu",
        **overrides,
    )
    return provisioner


def _red_node() -> NodeConfig:
    return _make_node(
        instance_id="n_red",
        node_type="red-raw-mezzanine",
        alias="red_mezzanine",
        execution_pattern=ExecutionPattern.AWS_BATCH,
    )


class TestCreateNodeJobDefinition:
    def test_registers_gpu_job_definition_with_shared_name(self):
        provisioner = _make_batch_provisioner()
        arn = provisioner.create_node_job_definition(
            PIPELINE_ID,
            _red_node(),
            IMAGE_URI,
            task_role_arn=PIPE_ROLE_ARN,
            memory_mb=10240,
            extra_env={"PLATFORM_API_BASE_URL": "https://api.example.com"},
            architecture="x86_64",
            timeout_seconds=21600,
        )
        assert arn == JOB_DEF_ARN
        kwargs = provisioner._batch.register_job_definition.call_args.kwargs
        # SAME name the Fargate path would use as a task family.
        assert kwargs["jobDefinitionName"] == build_ecs_task_family_name(
            "mlake", "dev", "pipe", PIPELINE_ID[:8], "red_mezzanine"
        )
        assert kwargs["type"] == "container"
        assert kwargs["platformCapabilities"] == ["EC2"]
        assert kwargs["retryStrategy"] == {"attempts": 1}  # SFN owns retries
        assert kwargs["timeout"] == {"attemptDurationSeconds": 21600}
        props = kwargs["containerProperties"]
        assert props["image"] == IMAGE_URI
        assert props["jobRoleArn"] == PIPE_ROLE_ARN
        assert props["executionRoleArn"].endswith("mlake-dev-node-exec")
        reqs = {r["type"]: r["value"] for r in props["resourceRequirements"]}
        assert reqs["GPU"] == "1"
        assert reqs["MEMORY"] == "10240"
        assert reqs["VCPU"] == "5"  # 10240 MiB / 1769 MB-per-vCPU
        env = {e["name"]: e["value"] for e in props["environment"]}
        assert env["NODE_COMPUTE_TIER"] == "aws_batch"
        assert env["NODE_BATCH_GPU"] == "1" and env["NODE_BATCH_VCPU"] == "5"
        assert env["NODE_BATCH_MEMORY_MB"] == "10240"
        assert "NODE_FARGATE_VCPU" not in env  # never priced from the Fargate book
        assert env["PIPELINE_ID"] == PIPELINE_ID and env["NODE_ALIAS"] == "red_mezzanine"
        assert env["PLATFORM_API_BASE_URL"] == "https://api.example.com"
        assert props["logConfiguration"]["options"]["awslogs-group"] == "/mlake/dev/ecs-nodes"
        assert (
            props["logConfiguration"]["options"]["awslogs-stream-prefix"]
            == kwargs["jobDefinitionName"]
        )

    def test_small_memory_floors_vcpus_and_memory(self):
        provisioner = _make_batch_provisioner()
        provisioner.create_node_job_definition(
            PIPELINE_ID,
            _red_node(),
            IMAGE_URI,
            task_role_arn=PIPE_ROLE_ARN,
            memory_mb=512,
            architecture="x86_64",
        )
        reqs = {
            r["type"]: r["value"]
            for r in provisioner._batch.register_job_definition.call_args.kwargs[
                "containerProperties"
            ]["resourceRequirements"]
        }
        assert reqs["VCPU"] == "2" and reqs["MEMORY"] == "2048"

    def test_no_timeout_omits_the_block(self):
        provisioner = _make_batch_provisioner()
        provisioner.create_node_job_definition(
            PIPELINE_ID, _red_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN, architecture="x86_64"
        )
        assert "timeout" not in provisioner._batch.register_job_definition.call_args.kwargs

    def test_arm64_image_is_rejected(self):
        """The GPU compute environment is x86 instances; an arm64 image never starts."""
        provisioner = _make_batch_provisioner()
        with pytest.raises(ValueError, match="x86_64"):
            provisioner.create_node_job_definition(
                PIPELINE_ID,
                _red_node(),
                IMAGE_URI,
                task_role_arn=PIPE_ROLE_ARN,
                architecture="arm64",
            )
        provisioner._batch.register_job_definition.assert_not_called()

    def test_default_architecture_is_arm64_and_therefore_rejected(self):
        provisioner = _make_batch_provisioner()
        with pytest.raises(ValueError, match="x86_64"):
            provisioner.create_node_job_definition(
                PIPELINE_ID, _red_node(), IMAGE_URI, task_role_arn=PIPE_ROLE_ARN
            )

    def test_tier_not_enabled_raises_clearly(self):
        provisioner = _make_provisioner(batch_client=MagicMock())  # no queue ARN
        with pytest.raises(ValueError, match="BATCH_JOB_QUEUE_ARN"):
            provisioner.create_node_job_definition(
                PIPELINE_ID,
                _red_node(),
                IMAGE_URI,
                task_role_arn=PIPE_ROLE_ARN,
                architecture="x86_64",
            )

    def test_job_definition_arn_is_deregistered_not_lambda_deleted(self):
        provisioner = _make_batch_provisioner()
        provisioner._delete_lambda(JOB_DEF_ARN)
        provisioner._batch.deregister_job_definition.assert_called_once_with(
            jobDefinition=JOB_DEF_ARN
        )
        provisioner._lambda.delete_function.assert_not_called()
        provisioner._ecs.deregister_task_definition.assert_not_called()


class TestBatchParallelRouting:
    def test_create_routes_aws_batch_node_to_job_definition(self):
        provisioner = _make_batch_provisioner()
        node = _red_node()
        node.configuration = {"timeout_seconds": 3600}
        diff = ResourceDiff(lambdas_to_create=[node])
        node_definitions = {
            "red-raw-mezzanine": {
                **_node_definitions()["audio-proxy"],
                "execution_pattern": "aws_batch",
                "architecture": "x86_64",
            }
        }
        arns = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123456789012:role/pipe-role",
            provisioner=provisioner,
            artifact_resolver=lambda _nt: ("", "sha256:abc"),
            tracker=ResourceTracker(),
            pipeline_id=PIPELINE_ID,
            node_definitions=node_definitions,
        )
        assert arns == {"red_mezzanine": JOB_DEF_ARN}
        provisioner._batch.register_job_definition.assert_called_once()
        assert provisioner._batch.register_job_definition.call_args.kwargs["timeout"] == {
            "attemptDurationSeconds": 3600
        }
        provisioner._ecs.register_task_definition.assert_not_called()
        provisioner._lambda.create_function.assert_not_called()
