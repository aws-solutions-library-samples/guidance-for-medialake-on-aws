"""ECS Fargate cluster for pipeline node execution (the ``ecs_fargate`` tier).

Nodes whose work outlives Lambda's 15-minute ceiling (full-length ffmpeg stem
extraction, long transcodes) run as Fargate tasks instead of Lambda
invocations. This construct owns everything STATIC about that tier:

* the **cluster** the ecs-dispatcher worker calls ``RunTask`` against;
* the **security group** node tasks run with (egress-only — a node task is a
  client of S3/EventBridge/Step Functions/the platform API, never a server);
* the shared **log group** every node container writes to via ``awslogs``
  (per-node Lambdas get per-function groups; ECS tasks share one group with
  per-family stream prefixes);
* the **task execution role** (image pull from the pipeline-nodes ECR repo +
  log delivery — what the ECS agent itself needs).

What is deliberately NOT here: task definitions. Those are per-(pipeline,
node) and are registered at RUNTIME by the pipeline deploy worker
(``create_node_task_definition``) and torn down through the
RuntimeResourceRegistry/sweeper path, exactly like per-pipeline Lambdas.

Also deliberately not here: the **task role**. A container runs as its
PIPELINE's role, not a cluster-wide one — see the long note at the point where
it would otherwise be created. The short version is that the derived bucket's
tenant-isolation policy makes a shared task role unable to write a tenant's
output at all.

The execution role name is FIXED (``{prefix}-{env}-pipeline-node-exec``)
because the provisioner role's ``iam:PassRole`` grant is written against that
literal name — a CDK-generated name would force a circular reference between
this stack and the provisioner role.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import SSMPaths
from constructs._cdk import Construct


@dataclass
class EcsNodeClusterProps:
    """Properties for :class:`EcsNodeCluster`."""

    environment: str
    resource_prefix: str
    vpc: ec2.IVpc
    log_retention: logs.RetentionDays = logs.RetentionDays.TWO_WEEKS
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class EcsNodeCluster(Construct):
    """Cluster + security group + execution role + log group for ECS nodes."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: EcsNodeClusterProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        prefix = props.resource_prefix
        env = props.environment

        # --- Cluster -----------------------------------------------------
        self.cluster = ecs.Cluster(
            self,
            "Cluster",
            cluster_name=f"{prefix}-{env}-pipeline-nodes",
            vpc=props.vpc,
            # Fargate-only: no capacity providers/EC2 to manage. Container
            # Insights stays off — node observability flows through the
            # middleware's lineage events and the shared log group, and
            # Insights bills per monitored resource.
            container_insights_v2=ecs.ContainerInsights.DISABLED,
        )

        # --- Security group (egress-only) --------------------------------
        self.security_group = ec2.SecurityGroup(
            self,
            "NodeTaskSg",
            vpc=props.vpc,
            security_group_name=f"{prefix}-{env}-pipeline-node-tasks",
            description="Pipeline node Fargate tasks (egress only)",
            allow_all_outbound=True,
        )

        # --- Shared log group ---------------------------------------------
        # One group for every node task, split by awslogs stream prefix
        # (= the task-definition family). The deploy worker bakes this name
        # into each task definition it registers.
        self.log_group = logs.LogGroup(
            self,
            "NodeTaskLogs",
            log_group_name=f"/{prefix}/{env}/pipeline-nodes/ecs",
            retention=props.log_retention,
            removal_policy=props.removal_policy,
        )

        # --- Task execution role (the ECS agent's identity) ---------------
        self.execution_role = iam.Role(
            self,
            "NodeTaskExecutionRole",
            role_name=f"{prefix}-{env}-pipeline-node-exec",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="Pipeline node Fargate task EXECUTION role (image pull + logs)",
        )
        # GetAuthorizationToken is account-scoped by the ECR API and does not
        # support resource-level permissions.
        self.execution_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcrAuth",
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            )
        )
        self.execution_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcrPullNodeImages",
                actions=[
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchCheckLayerAvailability",
                ],
                resources=[
                    # Pinned to THIS deployment's region and account. A wildcard
                    # on either would let the execution role pull from a
                    # same-named repository in any account the image reference
                    # happens to point at, which is a supply-chain hole rather
                    # than a convenience.
                    f"arn:aws:ecr:{Stack.of(self).region}:{Stack.of(self).account}"
                    f":repository/{prefix}-{env}-pipeline-nodes",
                ],
            )
        )
        self.log_group.grant_write(self.execution_role)

        # --- Task role: NOT created here, by design ---------------------------
        # An ecs_fargate node's container runs as its PIPELINE's role
        # (``{prefix}-{env}-pipe-role-{pipeline_id}``), which the deploy worker
        # already creates for the node Lambdas and passes as the task
        # definition's ``taskRoleArn``.
        #
        # A shared cluster-wide task role was the first design and it CANNOT
        # work: the derived bucket enforces tenant isolation in its bucket
        # policy, denying every writer that neither carries a ``TenantId``
        # principal tag nor is named ``{prefix}-{env}-pipe-role-*``. A shared
        # role is neither, so the very first real run failed with "explicit deny
        # in a resource-based policy" after transcoding successfully. Reusing
        # the per-pipeline role also means a container node has exactly the
        # permissions its Lambda equivalent has, instead of a second, broader
        # identity to keep in sync.
        #
        # The EXECUTION role below stays cluster-wide: it is the ECS agent's
        # identity (pull the image, ship logs) and touches no tenant data.

        # --- SSM exports ----------------------------------------------------
        # Published for cross-stack consumers and operational discovery
        # (deployment info tooling); the pipelines stack itself wires direct
        # references.
        ssm.StringParameter(
            self,
            "ClusterArnParam",
            parameter_name=SSMPaths.ecs_node_cluster_arn(prefix, env),
            string_value=self.cluster.cluster_arn,
            description="ECS cluster for pipeline node Fargate tasks",
        )
        ssm.StringParameter(
            self,
            "TaskSgParam",
            parameter_name=SSMPaths.ecs_node_security_group_id(prefix, env),
            string_value=self.security_group.security_group_id,
            description="Security group for pipeline node Fargate tasks",
        )
        ssm.StringParameter(
            self,
            "ExecRoleParam",
            parameter_name=SSMPaths.ecs_node_execution_role_arn(prefix, env),
            string_value=self.execution_role.role_arn,
            description="Task execution role for pipeline node Fargate tasks",
        )
        ssm.StringParameter(
            self,
            "LogGroupParam",
            parameter_name=SSMPaths.ecs_node_log_group(prefix, env),
            string_value=self.log_group.log_group_name,
            description="Shared log group for pipeline node Fargate tasks",
        )
