"""Deprovision construct — runtime resource sweeper for stack teardown.

Creates a sweeper Lambda plus a CloudFormation Custom Resource whose handler
invokes the sweeper on stack ``Delete``. Because the owning
:class:`DeprovisionStack` depends on every other stack, CloudFormation tears it
down FIRST on ``cdk destroy`` — so the sweep runs while every service DynamoDB
table (and the runtime resources they describe) still exist.

The sweeper reads runtime-resource records written by
``shared_utilities.runtime_registry.RuntimeResourceRegistry`` from each service
table and deletes the underlying AWS resources in dependency-safe order
(see ``shared_utilities.resource_sweeper``).

After the sweeper, the custom resource is polled (async provider) while a residue
Lambda runs the ``teardown_start`` sweep: it removes what CloudFormation cannot
delete itself while the stacks are live, such as the tables of the S3 Tables bucket
and the objects of buckets too large to empty within one Lambda run. Each poll is
a stateless re-scan, so a delete that outlasts 15 minutes resumes where it stopped.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import (
    CloudWatch,
    ColdTier,
    Deprovision,
    Edge,
    Lambda,
    PlatformBuckets,
    ResourceNames,
    SSMPaths,
)
from constants._core import naming_account

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from ..compute.layer_lookup import LayerLookupConstruct
from ..compute.residue_layer import BACKEND_SRC, create_residue_layer
from ..core.s3_grants import outside_platform_buckets


@dataclass
class DeprovisionServiceProps:
    """Properties for :class:`DeprovisionService`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming (e.g., "mlake").
        service_table_names: Physical DynamoDB table names to sweep. Defaults
            to the resolved :data:`Deprovision.SERVICE_TABLE_NAMES`.
        timeout_minutes: Maximum time for the sweep operation.
        removal_policy: Removal policy for owned resources.
        log_retention: CloudWatch log retention for the sweeper Lambda.
    """

    environment: str
    resource_prefix: str
    service_table_names: list[str] = field(default_factory=list)
    timeout_minutes: int = Deprovision.SWEEP_TIMEOUT_MINUTES
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    log_retention: logs.RetentionDays | None = None


class DeprovisionService(Construct):
    """Runtime resource sweeper construct.

    Creates:
    - A sweeper Lambda (uses the shared-utilities layer) that scans service
      tables and deletes recorded runtime resources.
    - A residue Lambda that empties what CloudFormation cannot delete itself
      (``teardown_start``), polled by the async provider until it is done.
    - A ``Delete``-only Custom Resource that invokes the sweeper on teardown.
    - SSM parameter exposing the sweeper Lambda ARN for on-demand invocation.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DeprovisionServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        self._table_names = props.service_table_names or Deprovision.service_table_names(
            props.environment, props.resource_prefix
        )

        self._sweeper = self._create_sweeper_lambda(stack)
        self._residue = self._create_residue_lambda(stack)
        self._create_custom_resource()

    # ------------------------------------------------------------------
    # Sweeper Lambda
    # ------------------------------------------------------------------

    def _create_sweeper_lambda(self, stack: Stack) -> lambda_.Function:
        """Create the sweeper Lambda function."""
        prefix = self._props.resource_prefix
        env = self._props.environment

        sweeper_name = f"{prefix}-{env}-deprovision-sweeper"

        log_group = logs.LogGroup(
            self,
            "SweeperLogGroup",
            log_group_name=f"/aws/lambda/{sweeper_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        # Lambda source lives under backend/src/deprovision/sweeper. Resolve to
        # the repo-root real ``backend`` dir (four parents from this file) rather
        # than the ``infra/backend`` symlink — CodeBuild checks out with
        # core.symlinks=false, turning the symlink into a plain file and breaking
        # asset staging (CannotFindAsset). Matches pre_deployment_validation.py.
        sweeper_path = (
            Path(__file__).parent.parent.parent.parent
            / "backend"
            / "src"
            / "deprovision"
            / "sweeper"
        )

        shared_utils_layer = LayerLookupConstruct.from_config(
            self,
            "SharedUtilsLayer",
            layer_name="shared-utilities",
            environment=env,
            resource_prefix=self._props.resource_prefix,
        )

        # AWS-managed Powertools layer — the sweeper imports
        # ``shared_utilities.resource_sweeper``, and the shared_utilities
        # package __init__ requires ``aws_lambda_powertools`` (not bundled in
        # the shared-utilities layer). Without it the sweeper fails at stack
        # teardown with ModuleNotFoundError.
        powertools_layer = lambda_.LayerVersion.from_layer_version_arn(
            self,
            "SweeperPowertoolsLayer",
            Lambda.powertools_layer_arn(Stack.of(self).region, "arm64"),
        )

        sweeper = lambda_.Function(
            self,
            "SweeperLambda",
            function_name=sweeper_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(sweeper_path)),
            timeout=Duration.minutes(self._props.timeout_minutes),
            memory_size=Deprovision.SWEEP_MEMORY_MB,
            description="Sweeps runtime-created AWS resources on stack teardown",
            layers=[shared_utils_layer, powertools_layer],
            log_group=log_group,
            environment={
                "SERVICE_TABLE_NAMES": ",".join(self._table_names),
                # Protect the sweeper's own resources from deletion.
                "PROTECTED_PHYSICAL_IDS": ",".join(
                    [
                        sweeper_name,
                        f"{self._props.resource_prefix}-{env}-deprovision-provider",
                    ]
                ),
                "POWERTOOLS_SERVICE_NAME": "deprovision-sweeper",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        self._grant_sweeper_permissions(stack, sweeper)
        return sweeper

    def _grant_sweeper_permissions(self, stack: Stack, sweeper: lambda_.Function) -> None:
        """Grant the sweeper delete-only perms scoped to the naming pattern."""
        prefix = self._props.resource_prefix
        env = self._props.environment
        name_glob = f"{prefix}-{env}-*"
        region = stack.region
        account = stack.account
        # Satellite rows carry their own region, so these grants span regions.
        any_region = "*"

        # DynamoDB: read + delete registry rows on service tables.
        table_arns: list[str] = []
        for table in self._table_names:
            table_arn = f"arn:aws:dynamodb:{region}:{account}:table/{table}"
            table_arns.append(table_arn)
            table_arns.append(f"{table_arn}/index/*")
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadDeleteServiceTables",
                actions=[
                    "dynamodb:Scan",
                    "dynamodb:Query",
                    "dynamodb:GetItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:BatchWriteItem",
                    # _record_sweep_outcome stamps a failed row with the error.
                    "dynamodb:UpdateItem",
                ],
                resources=table_arns,
            )
        )
        # The reviews and models-runtime tables are encrypted with the core customer-managed
        # key, so reading, writing or deleting their rows needs the key too. Only through
        # DynamoDB in this region: the key cannot be used directly or by any other service.
        # Extend this when a new CMK-encrypted table joins the sweep list
        # (tests/stacks/test_deprovision_table_coverage.py checks it).
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="UseCoreKeyThroughDynamoDb",
                actions=["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"],
                resources=[
                    ssm.StringParameter.value_for_string_parameter(
                        self, SSMPaths.core_kms_key_arn(prefix, env)
                    )
                ],
                conditions={"StringEquals": {"kms:ViaService": f"dynamodb.{region}.amazonaws.com"}},
            )
        )

        # Lambda: delete runtime-created functions + event source mappings.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeLambdas",
                actions=[
                    "lambda:DeleteFunction",
                    "lambda:GetFunction",
                    "lambda:ListEventSourceMappings",
                    "lambda:DeleteEventSourceMapping",
                    # Read-only, for the verify probe: an ESM has no name, only a
                    # UUID, so existence can only be established by getting it.
                    "lambda:GetEventSourceMapping",
                ],
                resources=[
                    f"arn:aws:lambda:{any_region}:{account}:function:{name_glob}",
                    # Event source mapping ARNs are not function-scoped; allow list/delete.
                    f"arn:aws:lambda:{any_region}:{account}:event-source-mapping:*",
                ],
            )
        )

        # A mapping that no longer exists is authorized against resource "*", not
        # its ARN, so the grant above answers AccessDenied where an unscoped caller
        # gets ResourceNotFoundException. One mapping deleted out of band (by hand,
        # or by an earlier partial teardown) then failed the whole sweep and left
        # DeprovisionStack in DELETE_FAILED, which stops `cdk destroy` before the
        # stacks holding the EventsV2 subscribers are deleted. Allowing "*" only
        # where the mapping's function, when Lambda knows it, is one of ours turns
        # that into "already absent" without widening what can be deleted.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweepMissingEventSourceMappings",
                actions=["lambda:DeleteEventSourceMapping", "lambda:GetEventSourceMapping"],
                resources=["*"],
                conditions={
                    "ArnLikeIfExists": {
                        "lambda:FunctionArn": (
                            f"arn:aws:lambda:{any_region}:{account}:function:{name_glob}"
                        )
                    }
                },
            )
        )

        # Step Functions: delete runtime-created state machines.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeStateMachines",
                actions=["states:DeleteStateMachine", "states:DescribeStateMachine"],
                resources=[f"arn:aws:states:{region}:{account}:stateMachine:{name_glob}"],
            )
        )

        # ECS: deregister runtime-registered node task definitions (the
        # ecs_fargate pipeline node tier). ecs:DeregisterTaskDefinition has NO
        # resource-level permissions (the Service Authorization Reference lists no
        # resource type; ECS authorizes it against "*"), so the ARN glob this used to
        # carry matched nothing and every task-definition entry failed AccessDenied
        # at teardown. Bounded in code instead: the sweeper deregisters only the
        # family:revision ids the runtime registry recorded for this deployment.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeregisterRuntimeTaskDefinitions",
                actions=["ecs:DeregisterTaskDefinition"],
                resources=["*"],
            )
        )
        # Same for the GPU tier's Batch job definitions (aws_batch nodes).
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeregisterRuntimeJobDefinitions",
                actions=["batch:DeregisterJobDefinition"],
                resources=[f"arn:aws:batch:{region}:{account}:job-definition/{name_glob}"],
            )
        )
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeRuntimeJobDefinitions",
                # No resource-level permissions on DescribeJobDefinitions (probe).
                actions=["batch:DescribeJobDefinitions"],
                resources=["*"],
            )
        )
        # Describe is read-only, for the verify probe (ACTIVE vs INACTIVE is the
        # existence signal). It must be a SEPARATE statement on "*":
        # ecs:DescribeTaskDefinition does not support resource-level
        # permissions, so an ARN-scoped grant is not a tighter grant — it is no
        # grant at all, and the probe would fail AccessDenied.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeRuntimeTaskDefinitions",
                actions=["ecs:DescribeTaskDefinition"],
                resources=["*"],
            )
        )

        # SQS: delete runtime-created queues.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeQueues",
                actions=["sqs:DeleteQueue", "sqs:GetQueueUrl"],
                resources=[f"arn:aws:sqs:{any_region}:{account}:{name_glob}"],
            )
        )

        # EventBridge: remove targets + delete runtime-created rules.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeRules",
                actions=[
                    "events:ListTargetsByRule",
                    "events:RemoveTargets",
                    "events:DeleteRule",
                    # Read-only, for the verify probe.
                    "events:DescribeRule",
                ],
                resources=[
                    f"arn:aws:events:{any_region}:{account}:rule/{name_glob}",
                    f"arn:aws:events:{any_region}:{account}:rule/*/{name_glob}",
                ],
            )
        )

        # EventsV2: delete runtime-created subscribers (pipeline trigger routes).
        # Subscriber ARNs are subscriber/{name}/{generated-id}; the name carries
        # the {prefix}-{env}- glob like every other runtime resource.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeSubscribers",
                actions=["events:DeleteSubscriber", "events:DescribeSubscriber"],
                resources=[f"arn:aws:events:{region}:{account}:subscriber/{name_glob}/*"],
            )
        )

        # EventBridge Scheduler: delete runtime-created schedules.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeSchedules",
                actions=["scheduler:DeleteSchedule", "scheduler:GetSchedule"],
                resources=[f"arn:aws:scheduler:{region}:{account}:schedule/*/{name_glob}"],
            )
        )

        # CloudWatch alarms: deletion requires resource "*" (alarm ARNs not
        # reliably scopable for DeleteAlarms across partitions).
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeAlarms",
                # DescribeAlarms is read-only, for the verify probe — and it is
                # the only way to tell whether an alarm exists, since
                # DeleteAlarms succeeds silently for alarms that do not.
                actions=["cloudwatch:DeleteAlarms", "cloudwatch:DescribeAlarms"],
                resources=["*"],
            )
        )

        # Model serving. Deployment-wide model
        # resources are PLATFORM rows in models-runtime and are named
        # ``{prefix}-{env}-model-*``. SageMaker LOWER-CASES names in its ARNs, so
        # the glob is lower-cased too — a mixed-case prefix would otherwise scope
        # the grant to ARNs that cannot exist. Describe* backs both the verify
        # probe and the post-DeleteEndpoint wait: an endpoint bills per
        # instance-hour until it is actually gone, so the sweeper polls
        # DescribeEndpoint rather than trusting the delete call.
        model_glob = f"{prefix}-{env}-model-*".lower()
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeModelEndpoints",
                actions=[
                    "sagemaker:DeleteEndpoint",
                    "sagemaker:DeleteEndpointConfig",
                    "sagemaker:DeleteModel",
                    "sagemaker:DescribeEndpoint",
                    "sagemaker:DescribeEndpointConfig",
                    "sagemaker:DescribeModel",
                ],
                resources=[
                    f"arn:aws:sagemaker:{region}:{account}:endpoint/{model_glob}",
                    f"arn:aws:sagemaker:{region}:{account}:endpoint-config/{model_glob}",
                    f"arn:aws:sagemaker:{region}:{account}:model/{model_glob}",
                ],
            )
        )

        # Application Auto Scaling: the endpoint's scalable target and its
        # policies, removed BEFORE the endpoint. Scalable-target ARNs carry a
        # SERVICE-GENERATED id (``scalable-target/0123abcd...``), not our name, so
        # the deployment glob cannot scope them; the mutating actions are held to
        # this account and region, and the sweeper only ever addresses targets a
        # registry row names (by namespace + resource id + dimension). The
        # Describe* actions do not support resource-level permissions at all.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeregisterRuntimeModelScaling",
                actions=[
                    "application-autoscaling:DeregisterScalableTarget",
                    "application-autoscaling:DeleteScalingPolicy",
                ],
                resources=[f"arn:aws:application-autoscaling:{region}:{account}:scalable-target/*"],
            )
        )
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeRuntimeModelScaling",
                actions=[
                    "application-autoscaling:DescribeScalableTargets",
                    "application-autoscaling:DescribeScalingPolicies",
                ],
                resources=["*"],
            )
        )

        # Model alarms, name-scoped. Redundant with the account-wide alarm grant
        # above today, and deliberately so: the model chain's grant must not
        # depend on that broader statement surviving a future tightening.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeModelAlarms",
                actions=["cloudwatch:DeleteAlarms", "cloudwatch:DescribeAlarms"],
                resources=[f"arn:aws:cloudwatch:{region}:{account}:alarm:{prefix}-{env}-model-*"],
            )
        )

        # CloudWatch Logs: delete runtime-created log groups. Registry rows of
        # type ``log_group`` have existed since runtime Lambdas started being
        # registered, but this role had no ``logs:`` grant at all, so every one
        # of those deletions failed AccessDenied and was recorded as a failed
        # sweep entry. Deleting a group also removes its subscription filters,
        # so the per-pipeline Step Functions log subscription needs no separate
        # teardown. Both ARN forms are granted because CloudWatch Logs matches
        # group-level actions against the group ARN with and without ``:*``.
        # The verify probe uses DescribeSubscriptionFilters on the exact name:
        # DescribeLogGroups authorizes only against ``log-group:*``, so a
        # name-scoped grant of it never worked.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeLogGroups",
                actions=[
                    "logs:DeleteLogGroup",
                    "logs:DeleteSubscriptionFilter",
                    "logs:DescribeSubscriptionFilters",
                ],
                resources=[
                    f"arn:aws:logs:{any_region}:{account}:log-group:/aws/lambda/{name_glob}",
                    f"arn:aws:logs:{any_region}:{account}:log-group:/aws/lambda/{name_glob}:*",
                    f"arn:aws:logs:{any_region}:{account}:log-group:"
                    f"/aws/vendedlogs/states/{name_glob}",
                    f"arn:aws:logs:{any_region}:{account}:log-group:"
                    f"/aws/vendedlogs/states/{name_glob}:*",
                    # lambda-container functions log to their own model-named group.
                    f"arn:aws:logs:{region}:{account}:log-group:{prefix}-{env}-model-*",
                    f"arn:aws:logs:{region}:{account}:log-group:{prefix}-{env}-model-*:*",
                ],
            )
        )

        # S3: remove Media Lake's storage-tiering lifecycle rules from connector
        # buckets. A rule is removed by reading the
        # bucket's configuration, dropping ours by id and writing the rest back, so
        # the sweeper needs the read as well as the write. LIMIT: for a cross-account
        # source bucket this grant is necessary but not sufficient, because the bucket's
        # own policy must also allow this role. A platform bucket is excluded: the tier
        # rules are only ever written to customer buckets, never to the deployment's own.
        #
        # The inventory actions are for LEGACY ``s3_inventory_config`` rows only.
        # Connectors no longer create inventory configurations, but deployments that
        # ran an older build still hold the rows and the configurations on their
        # connector buckets. ``s3:PutInventoryConfiguration`` is the action AWS
        # authorizes DeleteBucketInventoryConfiguration against; the Get is for the
        # verify probe.
        sweeper.add_to_role_policy(
            outside_platform_buckets(
                [
                    "s3:GetLifecycleConfiguration",
                    "s3:PutLifecycleConfiguration",
                    "s3:GetInventoryConfiguration",
                    "s3:PutInventoryConfiguration",
                ],
                resource_prefix=prefix,
                environment=env,
                account_id=account,
                sid="DeleteRuntimeLifecycleRules",
            )
        )

        # S3 Vectors: delete runtime-created indexes. Scoped to the deployment's
        # vector bucket. This is the one grant whose absence BLOCKS a stack
        # delete rather than leaking: the vector bucket is CDK-owned and
        # DeleteVectorBucket fails while any index remains inside it.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeVectorIndexes",
                actions=[
                    "s3vectors:DeleteIndex",
                    "s3vectors:GetIndex",
                    "s3vectors:ListIndexes",
                ],
                resources=[
                    f"arn:aws:s3vectors:{region}:{account}:bucket/{name_glob}",
                    f"arn:aws:s3vectors:{region}:{account}:bucket/{name_glob}/index/*",
                ],
            )
        )

        # Secrets Manager: delete runtime-created integration secrets.
        #
        # TWO patterns, because integration secret names are slash-separated
        # PATHS, not hyphenated names: `{prefix}-{env}/{tenant}/integration/{id}`.
        # The `{prefix}-{env}-*` glob requires a hyphen where those names have a
        # slash, so it matches none of them — every delete would have failed
        # AccessDenied, and the producer's best-effort catch would have hidden it.
        # The path form is granted explicitly rather than widening the glob to
        # `{prefix}-{env}*`, which would also match unrelated secrets whose names
        # merely start with the prefix.
        #
        # Secret ARNs also carry a random 6-character suffix AWS appends
        # (`{name}-AbCdEf`), which the trailing `*` in each pattern covers.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeSecrets",
                actions=[
                    "secretsmanager:DeleteSecret",
                    "secretsmanager:DescribeSecret",
                ],
                resources=[
                    f"arn:aws:secretsmanager:{region}:{account}:secret:{name_glob}",
                    f"arn:aws:secretsmanager:{region}:{account}:secret:{prefix}-{env}/*",
                ],
            )
        )

        # Rekognition: delete per-tenant face collections. Collection ARNs are
        # ``collection/{id}`` and the ids are prefix-named
        # (``{prefix}-{env}-t-{slug}-{hash}``), so the glob is exact.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeFaceCollections",
                actions=[
                    "rekognition:DeleteCollection",
                    "rekognition:DescribeCollection",
                ],
                resources=[f"arn:aws:rekognition:{region}:{account}:collection/{name_glob}"],
            )
        )

        # Bedrock managed Knowledge Bases: delete the per-tenant KBs the Search
        # Service provisions, and their data sources first (a KB refuses deletion
        # while one is attached). KB ARNs carry a SERVICE-GENERATED id
        # (``knowledge-base/ABCD1234EF``), not our name, so the deployment glob cannot
        # scope them the way it scopes everything above. The provisioning worker
        # therefore tags every KB with the deployment (``medialake:deployment =
        # {prefix}-{env}``) and this grant is conditioned on that tag. Data sources
        # are sub-resources of the KB ARN and inherit the condition.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeKnowledgeBases",
                actions=[
                    "bedrock:DeleteKnowledgeBase",
                    "bedrock:GetKnowledgeBase",
                    "bedrock:DeleteDataSource",
                    "bedrock:GetDataSource",
                ],
                resources=[f"arn:aws:bedrock:{region}:{account}:knowledge-base/*"],
                conditions={
                    "StringEquals": {"aws:ResourceTag/medialake:deployment": f"{prefix}-{env}"}
                },
            )
        )

        # IAM: clear permissions boundary + detach/delete policies + delete
        # runtime-created roles. Scoped to the naming pattern.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimeRoles",
                actions=[
                    "iam:DeleteRolePermissionsBoundary",
                    "iam:ListAttachedRolePolicies",
                    "iam:DetachRolePolicy",
                    "iam:ListRolePolicies",
                    "iam:DeleteRolePolicy",
                    "iam:ListInstanceProfilesForRole",
                    "iam:RemoveRoleFromInstanceProfile",
                    "iam:DeleteRole",
                    "iam:GetRole",
                ],
                resources=[f"arn:aws:iam::{account}:role/{name_glob}"],
            )
        )

        # IAM customer-managed policies, deleted LAST (DELETION_ORDER 80, after
        # iam_role at 70). DeletePolicy fails with DeleteConflict while any entity
        # attaches the policy OR uses it as a permissions boundary, and while any
        # non-default version exists — hence the detach/boundary-clear/version
        # actions alongside the delete.
        #
        # The detach and boundary-clear actions are NOT scoped to the policy ARN:
        # they act on the ENTITY (role/user/group) that holds the policy, so their
        # resource is the entity. Roles stay within the deployment's name glob;
        # user and group actions are unscoped because a runtime-created policy
        # could in principle be attached to an operator identity outside the glob,
        # and leaving it attached is what makes the policy undeletable.
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteRuntimePolicies",
                actions=[
                    "iam:ListEntitiesForPolicy",
                    "iam:ListPolicyVersions",
                    "iam:DeletePolicyVersion",
                    "iam:DeletePolicy",
                    "iam:GetPolicy",
                ],
                resources=[f"arn:aws:iam::{account}:policy/{name_glob}"],
            )
        )
        sweeper.add_to_role_policy(
            iam.PolicyStatement(
                sid="DetachRuntimePoliciesFromEntities",
                actions=[
                    "iam:DetachUserPolicy",
                    "iam:DetachGroupPolicy",
                    "iam:DeleteUserPermissionsBoundary",
                    # Read before clearing: the sweeper clears a permissions
                    # boundary only when the boundary IS the policy being
                    # deleted, so it has to read the entity's current boundary
                    # first. Without this the check cannot run.
                    "iam:GetUser",
                ],
                resources=[
                    f"arn:aws:iam::{account}:user/*",
                    f"arn:aws:iam::{account}:group/*",
                ],
            )
        )

    # ------------------------------------------------------------------
    # Residue Lambda (teardown_start, polled by the async provider)
    # ------------------------------------------------------------------

    def _create_residue_lambda(self, stack: Stack) -> lambda_.Function:
        """Create the residue sweep Lambda that backs the provider's ``isComplete``."""
        prefix = self._props.resource_prefix
        env = self._props.environment
        residue_name = f"{prefix}-{env}-deprovision-residue"

        log_group = logs.LogGroup(
            self,
            "ResidueLogGroup",
            log_group_name=f"/aws/lambda/{residue_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        residue = lambda_.Function(
            self,
            "ResidueLambda",
            function_name=residue_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(BACKEND_SRC / "deprovision" / "residue")),
            layers=[create_residue_layer(self, "ResidueLayer")],
            timeout=Duration.minutes(self._props.timeout_minutes),
            memory_size=Deprovision.SWEEP_MEMORY_MB,
            description="Empties what CloudFormation cannot delete itself at teardown start",
            log_group=log_group,
            environment={
                "RESOURCE_PREFIX": prefix,
                "ENVIRONMENT": env,
                "HOME_REGION": stack.region,
                # Segments only: the bucket names need the account and region, which
                # the Lambda reads from its own ARN and HOME_REGION.
                "PLATFORM_BUCKET_NAMES": ",".join(PlatformBuckets.NAMES),
                "TABLE_BUCKET_NAME": ColdTier.table_bucket_name(prefix, env),
                "VECTOR_BUCKET_NAME": ResourceNames.vector_bucket_name(env, prefix),
                "OWN_STACK_NAME": stack.stack_name,
                "RESIDUE_BUDGET_SECONDS": str(Deprovision.RESIDUE_BUDGET_SECONDS),
                "POWERTOOLS_SERVICE_NAME": "deprovision-residue",
            },
        )
        self._grant_residue_permissions(stack, residue)
        return residue

    def _grant_residue_permissions(self, stack: Stack, fn: lambda_.Function) -> None:
        """Least-privilege grants for the ``teardown_start`` residue sweep.

        Everything is scoped to this prefix and environment. A ``*`` resource appears
        only on List actions the service cannot scope, each commented. The sweep never
        deletes a bucket here: CloudFormation owns that, so there is no DeleteBucket.
        """
        prefix = self._props.resource_prefix
        env = self._props.environment
        account = stack.account
        partition = stack.partition
        home = stack.region
        edge = Edge.REGION
        regions = [home] if home == edge else [home, edge]
        name_glob = f"{prefix}-{env}-*"

        def add(sid: str, actions: list[str], resources: list[str]) -> None:
            fn.add_to_role_policy(
                iam.PolicyStatement(sid=sid, actions=actions, resources=resources)
            )

        # CloudFormation: ListStacks has no resource-level support. Dead stacks of
        # this environment are deleted in the home region and the edge region.
        add("ResidueCfnListStacks", ["cloudformation:ListStacks"], ["*"])
        add(
            "ResidueCfnStacks",
            [
                "cloudformation:DescribeStacks",
                "cloudformation:ListStackResources",
                "cloudformation:GetTemplate",
                "cloudformation:DeleteStack",
            ],
            [f"arn:{partition}:cloudformation:{r}:{account}:stack/{name_glob}/*" for r in regions],
        )

        # S3 Tables and S3 Vectors: exact bucket names. The List calls have no
        # resource-level support.
        table_bucket = ColdTier.table_bucket_name(prefix, env)
        vector_bucket = ResourceNames.vector_bucket_name(env, prefix)
        add("ResidueS3TablesList", ["s3tables:ListTableBuckets"], ["*"])
        add(
            "ResidueS3TablesManage",
            [
                "s3tables:ListNamespaces",
                "s3tables:ListTables",
                "s3tables:DeleteTable",
                "s3tables:DeleteNamespace",
            ],
            [
                f"arn:{partition}:s3tables:{home}:{account}:bucket/{table_bucket}",
                f"arn:{partition}:s3tables:{home}:{account}:bucket/{table_bucket}/table/*",
            ],
        )
        add("ResidueS3VectorsList", ["s3vectors:ListVectorBuckets"], ["*"])
        add(
            "ResidueS3VectorsManage",
            ["s3vectors:ListIndexes", "s3vectors:DeleteIndex"],
            [
                f"arn:{partition}:s3vectors:{home}:{account}:bucket/{vector_bucket}",
                f"arn:{partition}:s3vectors:{home}:{account}:bucket/{vector_bucket}/index/*",
            ],
        )

        # S3: ListAllMyBuckets has no resource-level support. Objects are emptied only
        # in this environment's named platform buckets, with the account when this
        # synth knows it (a token has no usable prefix).
        acct7 = (naming_account(account) or "")[:7] or "*"
        bucket_arns = [
            f"arn:{partition}:s3:::{prefix}-{env}-{n}-{acct7}-{home}" for n in PlatformBuckets.NAMES
        ]
        add("ResidueS3ListBuckets", ["s3:ListAllMyBuckets"], ["*"])
        add(
            "ResidueS3PlatformBuckets",
            [
                "s3:ListBucket",
                "s3:ListBucketVersions",
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
            ],
            bucket_arns + [f"{arn}/*" for arn in bucket_arns],
        )

    # ------------------------------------------------------------------
    # Custom Resource (Delete-only)
    # ------------------------------------------------------------------

    def _create_custom_resource(self) -> None:
        """Create the Delete-only Custom Resource that invokes the sweeper."""
        prefix = self._props.resource_prefix
        env = self._props.environment

        handler_log_group = logs.LogGroup(
            self,
            "ProviderHandlerLogGroup",
            log_group_name=f"/aws/lambda/{prefix}-{env}-deprovision-provider",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        provider_handler = lambda_.Function(
            self,
            "ProviderHandler",
            function_name=f"{prefix}-{env}-deprovision-provider",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="index.handler",
            code=lambda_.Code.from_inline(self._get_provider_handler_code()),
            timeout=Duration.minutes(self._props.timeout_minutes + 1),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Custom Resource provider for runtime resource deprovision",
            log_group=handler_log_group,
            environment={
                "SWEEPER_FUNCTION_NAME": self._sweeper.function_name,
                # Wait past the sweeper's own timeout, so a long healthy sweep is
                # never cut off by the client (botocore's default is 60 s).
                "SWEEP_READ_TIMEOUT_SECONDS": str(self._props.timeout_minutes * 60 + 30),
            },
        )

        # The provider invokes the sweeper synchronously on Delete.
        self._sweeper.grant_invoke(provider_handler)

        provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=provider_handler,
                # Async: the residue Lambda is polled until the teardown_start sweep
                # reports nothing pending, so huge buckets outlast one Lambda run.
                is_complete_handler=self._residue,
                query_interval=Deprovision.RESIDUE_QUERY_INTERVAL_SECONDS,
                total_timeout=Deprovision.RESIDUE_TOTAL_TIMEOUT_MINUTES * 60,
                removal_policy=self._props.removal_policy,
            ),
        )

        # Custom Resource — the sweep runs only on stack Delete (see handler).
        self._custom_resource = CustomResource(
            self,
            "DeprovisionResource",
            service_token=provider.service_token,
            removal_policy=self._props.removal_policy,
            properties={
                "Environment": env,
                "ResourcePrefix": prefix,
                # Bump to force the CR to update if table list changes (no-op
                # on Create/Update; only Delete triggers the sweep).
                "ServiceTables": ",".join(self._table_names),
            },
        )

    def _get_provider_handler_code(self) -> str:
        """Return the inline provider Lambda handler code.

        The sweep runs ONLY on ``Delete``. On Create/Update the handler is a
        no-op: runtime resources are removed during normal entity lifecycle and
        on teardown, never on deploy.
        """
        return '''
import json
import os
import boto3
import logging
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# One attempt, no client retries: a retried invoke would start a second sweep
# while the first is still running. The read timeout outlasts the sweeper.
lambda_client = boto3.client(
    "lambda",
    config=Config(
        read_timeout=int(os.environ.get("SWEEP_READ_TIMEOUT_SECONDS", "900")),
        connect_timeout=10,
        retries={"total_max_attempts": 1},
    ),
)

def _failure_summary(status, report, body, budget=900):
    """The failure message CloudFormation shows, with the failed resources first.

    CloudFormation keeps about a thousand characters of a custom resource's failure
    reason. The sweeper's report lists every deleted resource before the failed ones,
    so clipping the raw body kept the counts and the deleted list and dropped the
    only part an operator needs. The full report stays in this function's log.
    """
    if not isinstance(report, dict):
        return f"Sweep did not succeed (status={status}): {str(body)[:budget]}"
    head = (
        f"Sweep did not succeed (status={status}): "
        f"deleted={report.get('deleted_count')} "
        f"already_absent={report.get('already_absent_count')} "
        f"failed={report.get('failed_count')}"
    )
    failed = report.get("failed") or []
    parts = []
    for item in failed:
        if not isinstance(item, dict):
            continue
        physical_id = str(item.get("physical_id", "")).rsplit("/", 2)
        short_id = "/".join(physical_id[-2:]) if len(physical_id) > 2 else physical_id[-1]
        parts.append(f"{item.get('resource_type')} {short_id}: {str(item.get('error', ''))[:120]}")
    message = head
    for index, part in enumerate(parts):
        if len(message) + len(part) + 3 > budget:
            message += f"; +{len(parts) - index} more (see the sweeper log)"
            break
        message += f"; {part}"
    return message


def handler(event, context):
    """Handle Custom Resource events. Sweep only on Delete."""
    logger.info(f"Event: {json.dumps(event)}")

    request_type = event["RequestType"]
    props = event.get("ResourceProperties", {})
    physical_id = f"deprovision-{props.get('Environment')}"

    if request_type != "Delete":
        logger.info(f"{request_type} request - sweep only runs on Delete, skipping")
        return {"PhysicalResourceId": physical_id}

    function_name = os.environ["SWEEPER_FUNCTION_NAME"]
    logger.info(f"Invoking sweeper on stack delete: {function_name}")

    # A failed sweep fails the Delete, so CloudFormation reports it and the
    # stack stays in DELETE_FAILED instead of leaving runtime resources behind
    # unnoticed. Fix the cause, then retry the delete; the sweep is idempotent.
    try:
        resp = lambda_client.invoke(
            FunctionName=function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps({"action": "sweep", "trigger": "cfn_delete"}).encode("utf-8"),
        )
    except Exception as e:
        logger.error(f"Sweeper invocation failed: {str(e)}")
        raise RuntimeError(f"Sweeper invocation failed: {str(e)[:512]}") from e

    payload = resp.get("Payload")
    body = payload.read().decode("utf-8") if payload else "{}"
    func_error = resp.get("FunctionError")
    logger.info(f"Sweeper response (FunctionError={func_error}): {body}")

    if func_error:
        raise RuntimeError(f"Sweeper reported FunctionError {func_error}: {body[:512]}")

    try:
        report = json.loads(body)
        status = report.get("status")
    except (ValueError, AttributeError):
        report, status = {}, None
    if status != "success":
        raise RuntimeError(_failure_summary(status, report, body))

    return {"PhysicalResourceId": physical_id, "Data": {"SweepResult": body[:1024]}}
'''

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def sweeper_lambda(self) -> lambda_.Function:
        """Get the sweeper Lambda function."""
        return self._sweeper

    @property
    def residue_lambda(self) -> lambda_.Function:
        """Get the residue sweep Lambda function."""
        return self._residue

    @property
    def custom_resource(self) -> CustomResource:
        """Get the Custom Resource."""
        return self._custom_resource
