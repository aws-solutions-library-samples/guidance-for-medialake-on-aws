"""AWS Batch GPU compute for pipeline node execution (the ``aws_batch`` tier).

The Fargate tier (:mod:`ecs_node_cluster`) runs long container work with no
GPU and at most 200 GiB of disk. Some nodes need what Fargate cannot offer —
``red-raw-mezzanine`` 1.1.0 decodes REDCODE RAW with REDline's CUDA path,
which is 10–30× faster than its CPU path and needs the whole camera clip on
local disk — so this construct owns the STATIC half of a second container tier:

* a **managed EC2 compute environment** of NVIDIA GPU instances that scales
  from zero (an idle deployment pays nothing) up to ``max_vcpus``, optionally
  on Spot;
* a **launch template** whose only job is a large root EBS volume — Batch's
  ECS GPU-optimized AMI carries the NVIDIA driver and container runtime, so
  the container sees ``/dev/nvidia*`` and the driver libraries without the
  image shipping any of it, but its default 30 GiB root disk is far too small
  for a staged RED clip plus a ProRes output;
* a **job queue** the dispatcher submits to.

What is deliberately NOT here, mirroring the ECS construct: job definitions
(per-(pipeline, node), registered at RUNTIME by the deploy worker's
``create_node_job_definition`` and swept through the RuntimeResourceRegistry),
and the job role (a job runs as its PIPELINE's role for the same
tenant-isolation reason the Fargate task does). The **execution role and log
group are the ECS tier's**: Batch on EC2 runs on ECS, so the same
``ecs-tasks.amazonaws.com`` principal pulls the image and ships ``awslogs`` to
the same shared node log group, and there is nothing to gain from a second
copy of either.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import jsii
from aws_cdk import AspectPriority, Aspects, CfnResource, IAspect, Stack
from aws_cdk import aws_batch as batch
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm

from constants import SSMPaths
from constructs._cdk import Construct


@jsii.implements(IAspect)
class _TagDigestName:
    """Name the compute environment ``base`` plus a digest of its rendered tags.

    ``Tags`` is a create-only property of ``AWS::Batch::ComputeEnvironment`` (the only
    such type in this app), so any tag change replaces the environment, and
    CloudFormation cannot replace a resource that keeps a fixed name: a
    ``deploy-config.yaml`` tag edit failed PipelinesServiceStack outright. Folding the
    tags into the name keeps the ``{prefix}-{env}-`` convention, keeps the name stable
    while the tags are unchanged, and gives a tag change the new name its replacement
    needs. Nothing looks the environment up by name: consumers read its ARN from SSM.

    Registered at ``READONLY`` priority so it runs after ``Tags.of(...)`` (mutating
    priority) has finished, and reads the tags the template will actually carry.
    """

    def __init__(self, base: str) -> None:
        self._base = base

    def visit(self, node) -> None:
        if not isinstance(node, CfnResource) or node.cfn_resource_type != (
            "AWS::Batch::ComputeEnvironment"
        ):
            return
        tags = node.tags.render_tags() or {}
        digest = hashlib.sha256(json.dumps(tags, sort_keys=True).encode()).hexdigest()[:8]
        node.add_property_override("ComputeEnvironmentName", f"{self._base}-{digest}")


@dataclass
class BatchGpuNodeComputeProps:
    """Properties for :class:`BatchGpuNodeCompute`.

    Attributes:
        environment: Deployment environment name.
        resource_prefix: Resource prefix.
        vpc: The platform VPC; instances launch in its private subnets.
        security_group: Egress-only security group for node containers. The
            ECS tier's group is passed in so both tiers share one network
            posture.
        instance_types: EC2 GPU instance types Batch may launch, in preference
            order (all must be x86_64 NVIDIA — the node images are amd64).
        max_vcpus: Environment-wide ceiling on running vCPUs.
        spot: Use Spot capacity.
        root_volume_gib: Root EBS size per instance (the clip staging disk).
    """

    environment: str
    resource_prefix: str
    vpc: ec2.IVpc
    security_group: ec2.ISecurityGroup
    instance_types: list[str] = field(
        default_factory=lambda: ["g6.2xlarge", "g5.2xlarge", "g4dn.2xlarge"]
    )
    max_vcpus: int = 64
    spot: bool = False
    root_volume_gib: int = 500


class BatchGpuNodeCompute(Construct):
    """Compute environment + launch template + job queue for aws_batch nodes."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: BatchGpuNodeComputeProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        prefix = props.resource_prefix
        env = props.environment
        stack = Stack.of(self)

        # --- Instance role (the EC2 host's identity, not the job's) -----------
        # What the ECS agent on each instance needs: join the cluster Batch
        # manages, pull the agent's own bits, ship instance-level logs. Job
        # containers run as the per-pipeline job role, so this stays minimal.
        self.instance_role = iam.Role(
            self,
            "InstanceRole",
            role_name=f"{prefix}-{env}-pipeline-node-gpu-instance",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            description="AWS Batch GPU node compute - EC2 instance (ECS agent) role",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AmazonEC2ContainerServiceforEC2Role"
                ),
                # SSM agent so an operator can reach an instance without SSH
                # or a bastion; the security group has no inbound rules.
                iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore"),
            ],
        )

        # --- Launch template: a root disk big enough to stage a RED clip --------
        # Batch's ECS GPU-optimized AMI (ECS_AL2023_NVIDIA) provides the NVIDIA
        # driver + container runtime; the launch template must NOT set an AMI
        # or Batch cannot manage image updates. The root device name is the
        # AMI's; /dev/xvda is what the Amazon Linux ECS AMIs use.
        self.launch_template = ec2.LaunchTemplate(
            self,
            "LaunchTemplate",
            launch_template_name=f"{prefix}-{env}-pipeline-node-gpu",
            block_devices=[
                ec2.BlockDevice(
                    device_name="/dev/xvda",
                    volume=ec2.BlockDeviceVolume.ebs(
                        props.root_volume_gib,
                        volume_type=ec2.EbsDeviceVolumeType.GP3,
                        encrypted=True,
                        delete_on_termination=True,
                        # Staging a clip is a sequential write of tens of GB
                        # followed by REDline's read; gp3's baseline 125 MiB/s
                        # would make the disk the bottleneck ahead of the GPU.
                        throughput=500,
                        iops=6000,
                    ),
                )
            ],
            require_imdsv2=True,
            http_tokens=ec2.LaunchTemplateHttpTokens.REQUIRED,
        )

        # --- Compute environment ------------------------------------------------
        instance_types = [ec2.InstanceType(t) for t in props.instance_types]
        self.compute_environment = batch.ManagedEc2EcsComputeEnvironment(
            self,
            "ComputeEnvironment",
            # Placeholder; _TagDigestName sets the real name after the tag aspects.
            compute_environment_name=f"{prefix}-{env}-pipeline-node-gpu",
            vpc=props.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[props.security_group],
            instance_types=instance_types,
            use_optimal_instance_classes=False,
            images=[batch.EcsMachineImage(image_type=batch.EcsMachineImageType.ECS_AL2023_NVIDIA)],
            instance_role=self.instance_role,
            launch_template=self.launch_template,
            # Scale to zero: no instance exists until a job is RUNNABLE.
            minv_cpus=0,
            maxv_cpus=props.max_vcpus,
            spot=props.spot,
            allocation_strategy=(
                batch.AllocationStrategy.SPOT_PRICE_CAPACITY_OPTIMIZED
                if props.spot
                else batch.AllocationStrategy.BEST_FIT_PROGRESSIVE
            ),
            # Batch manages the AMI; when it rolls a new image, replace
            # instances rather than failing the update.
            update_to_latest_image_version=True,
            replace_compute_environment=False,
            terminate_on_update=False,
        )

        cfn_ce = self.compute_environment.node.default_child
        Aspects.of(cfn_ce).add(
            _TagDigestName(f"{prefix}-{env}-pipeline-node-gpu"),
            priority=AspectPriority.READONLY,
        )

        # --- Job queue ------------------------------------------------------------
        self.job_queue = batch.JobQueue(
            self,
            "JobQueue",
            job_queue_name=f"{prefix}-{env}-pipeline-node-gpu",
            priority=1,
            compute_environments=[
                batch.OrderedComputeEnvironment(
                    compute_environment=self.compute_environment, order=1
                )
            ],
        )

        # --- SSM exports ----------------------------------------------------------
        ssm.StringParameter(
            self,
            "JobQueueArnParam",
            parameter_name=SSMPaths.batch_gpu_job_queue_arn(prefix, env),
            string_value=self.job_queue.job_queue_arn,
            description="AWS Batch job queue for pipeline node GPU jobs (aws_batch tier)",
        )
        ssm.StringParameter(
            self,
            "ComputeEnvironmentArnParam",
            parameter_name=SSMPaths.batch_gpu_compute_environment_arn(prefix, env),
            string_value=self.compute_environment.compute_environment_arn,
            description="AWS Batch GPU compute environment for pipeline nodes",
        )
        ssm.StringParameter(
            self,
            "InstanceTypesParam",
            parameter_name=SSMPaths.batch_gpu_instance_types(prefix, env),
            string_value=",".join(props.instance_types),
            description="GPU instance types the aws_batch node tier may launch",
        )
        self._region = stack.region

    @property
    def job_definition_arn_glob(self) -> str:
        """IAM resource glob covering every runtime-registered node job definition."""
        stack = Stack.of(self)
        return (
            f"arn:aws:batch:{stack.region}:{stack.account}:job-definition/"
            f"{self._props.resource_prefix}-{self._props.environment}-pipe-*"
        )
