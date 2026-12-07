"""CDK tests for the AWS Batch GPU node tier (``aws_batch`` execution pattern).

The tier is OPTIONAL and off by default (``batch_gpu.enabled: false``): GPU
instance-hours are the platform's most expensive compute and the tier's only
consumer needs a licence-gated bring-your-own binary. These tests pin both
postures:

* disabled → no Batch resources at all, and the dispatcher / deploy worker see
  an EMPTY ``BATCH_JOB_QUEUE_ARN`` (they refuse aws_batch nodes clearly);
* enabled → a scale-from-zero GPU compute environment on the ECS GPU AMI, a
  launch template with the large encrypted root volume, a job queue, and the
  dispatcher/deploy-worker wiring + IAM.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Tags
from aws_cdk.assertions import Match, Template

from config.models.merged_models import BatchGpuConfig
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps


def _create_stack(batch_gpu: BatchGpuConfig | None, tags: dict[str, str] | None = None) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app, "Core-dev", props=CoreStackProps(environment="dev", resource_prefix="mlake"), env=env
    )
    stack = PipelinesServiceStack(
        app,
        "Pipelines-dev",
        props=PipelinesServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            batch_gpu=batch_gpu,
        ),
        env=env,
    )
    for key, value in (tags or {}).items():
        Tags.of(stack).add(key, value)
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def disabled() -> Template:
    return _create_stack(None)


@pytest.fixture(scope="module")
def enabled() -> Template:
    return _create_stack(
        BatchGpuConfig(
            enabled=True,
            instance_types=["g6.2xlarge", "g5.2xlarge"],
            max_vcpus=32,
            spot=True,
            root_volume_gib=750,
        )
    )


def _env_of(template: Template, function_name_suffix: str) -> dict:
    fns = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"FunctionName": Match.string_like_regexp(f".*{function_name_suffix}$")}},
    )
    assert len(fns) == 1, f"expected one function ending {function_name_suffix}, got {list(fns)}"
    return next(iter(fns.values()))["Properties"]["Environment"]["Variables"]


class TestDisabledByDefault:
    def test_no_batch_resources(self, disabled: Template) -> None:
        disabled.resource_count_is("AWS::Batch::ComputeEnvironment", 0)
        disabled.resource_count_is("AWS::Batch::JobQueue", 0)

    def test_dispatcher_and_deploy_worker_carry_an_empty_queue(self, disabled: Template) -> None:
        assert _env_of(disabled, "pipeline-ecs-dispatcher")["BATCH_JOB_QUEUE_ARN"] == ""
        assert _env_of(disabled, "pipeline-deploy-worker")["BATCH_JOB_QUEUE_ARN"] == ""

    def test_provisioner_can_already_manage_job_definitions(self, disabled: Template) -> None:
        """Granted unconditionally so enabling the tier is a config change only."""
        disabled.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "BatchJobDefinitionRegister",
                                    "Action": [
                                        "batch:RegisterJobDefinition",
                                        "batch:DescribeJobDefinitions",
                                    ],
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestEnabled:
    def test_compute_environment_is_managed_gpu_scale_to_zero(self, enabled: Template) -> None:
        enabled.resource_count_is("AWS::Batch::ComputeEnvironment", 1)
        enabled.has_resource_properties(
            "AWS::Batch::ComputeEnvironment",
            {
                "Type": "managed",
                "ComputeEnvironmentName": Match.string_like_regexp(
                    r"^mlake-dev-pipeline-node-gpu-[0-9a-f]{8}$"
                ),
                "ComputeResources": Match.object_like(
                    {
                        "Type": "SPOT",
                        "AllocationStrategy": "SPOT_PRICE_CAPACITY_OPTIMIZED",
                        "MinvCpus": 0,
                        "MaxvCpus": 32,
                        "InstanceTypes": ["g6.2xlarge", "g5.2xlarge"],
                        "Ec2Configuration": [{"ImageType": "ECS_AL2023_NVIDIA"}],
                    }
                ),
            },
        )

    def test_on_demand_when_spot_is_off(self) -> None:
        template = _create_stack(BatchGpuConfig(enabled=True, spot=False))
        template.has_resource_properties(
            "AWS::Batch::ComputeEnvironment",
            {
                "ComputeResources": Match.object_like(
                    {"Type": "EC2", "AllocationStrategy": "BEST_FIT_PROGRESSIVE"}
                )
            },
        )

    def test_launch_template_has_the_clip_staging_disk(self, enabled: Template) -> None:
        enabled.has_resource_properties(
            "AWS::EC2::LaunchTemplate",
            {
                "LaunchTemplateName": "mlake-dev-pipeline-node-gpu",
                "LaunchTemplateData": Match.object_like(
                    {
                        "BlockDeviceMappings": [
                            {
                                "DeviceName": "/dev/xvda",
                                "Ebs": Match.object_like(
                                    {
                                        "VolumeSize": 750,
                                        "VolumeType": "gp3",
                                        "Encrypted": True,
                                        "DeleteOnTermination": True,
                                    }
                                ),
                            }
                        ],
                        "MetadataOptions": {"HttpTokens": "required"},
                    }
                ),
            },
        )

    def test_job_queue_targets_the_environment(self, enabled: Template) -> None:
        enabled.resource_count_is("AWS::Batch::JobQueue", 1)
        enabled.has_resource_properties(
            "AWS::Batch::JobQueue",
            {"JobQueueName": "mlake-dev-pipeline-node-gpu", "Priority": 1, "State": "ENABLED"},
        )

    def test_dispatcher_and_deploy_worker_get_the_queue(self, enabled: Template) -> None:
        for suffix in ("pipeline-ecs-dispatcher", "pipeline-deploy-worker"):
            value = _env_of(enabled, suffix)["BATCH_JOB_QUEUE_ARN"]
            assert value != "" and "Ref" in str(value) or "Fn::GetAtt" in str(value)

    def test_dispatcher_can_submit_and_list_but_only_within_the_naming_glob(
        self, enabled: Template
    ) -> None:
        enabled.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "SubmitNodeBatchJobs",
                                    "Action": ["batch:SubmitJob", "batch:TagResource"],
                                    "Resource": Match.array_with(
                                        [
                                            "arn:aws:batch:us-east-1:123456789012:job-definition/mlake-dev-pipe-*"
                                        ]
                                    ),
                                }
                            ),
                            Match.object_like(
                                {"Sid": "ListNodeBatchJobs", "Action": "batch:ListJobs"}
                            ),
                        ]
                    )
                }
            },
        )

    def test_ssm_exports(self, enabled: Template) -> None:
        for name in (
            "/mlake/dev/pipeline-nodes/batch-gpu/job-queue-arn",
            "/mlake/dev/pipeline-nodes/batch-gpu/compute-environment-arn",
            "/mlake/dev/pipeline-nodes/batch-gpu/instance-types",
        ):
            enabled.has_resource_properties("AWS::SSM::Parameter", {"Name": name})


class TestComputeEnvironmentNameTracksTags:
    """``Tags`` is create-only on AWS::Batch::ComputeEnvironment.

    A tag change replaces the environment, and a fixed name made that replacement
    impossible: ``UPDATE_FAILED ... cannot update a stack when a custom-named resource
    requires replacing`` on a test deployment after a deploy-config.yaml tag edit.
    """

    @staticmethod
    def _name(template: Template) -> str:
        (ce,) = template.find_resources("AWS::Batch::ComputeEnvironment").values()
        return ce["Properties"]["ComputeEnvironmentName"]

    def test_same_tags_same_name(self) -> None:
        cfg = BatchGpuConfig(enabled=True)
        a = self._name(_create_stack(cfg, {"owner": "media"}))
        b = self._name(_create_stack(cfg, {"owner": "media"}))
        assert a == b

    def test_a_tag_change_renames_the_environment(self) -> None:
        cfg = BatchGpuConfig(enabled=True)
        a = self._name(_create_stack(cfg, {"owner": "media"}))
        b = self._name(_create_stack(cfg, {"owner": "platform"}))
        assert a != b
        assert a.startswith("mlake-dev-pipeline-node-gpu-")
        assert b.startswith("mlake-dev-pipeline-node-gpu-")

    def test_name_fits_the_batch_limit(self) -> None:
        assert len(self._name(_create_stack(BatchGpuConfig(enabled=True)))) <= 128
