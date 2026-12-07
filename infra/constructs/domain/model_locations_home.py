"""Home side of runtime-model locations.

Built inside ``ModelRuntimeStack`` under its own scope so its roles carry their own boundary,
``{prefix}-{env}-modelctl-location-home-boundary``, not the runtime boundary (which is at IAM's
6,144-character limit and allows none of this). It creates:

* the ``modelctl-status`` bus, whose policy the location worker alone writes (one statement per
  pinned location), and the rule sending status events to the verifier;
* ``modelctl-location-manager``: assumable only by the location worker with a source identity; its
  identity policy allows assuming ``{prefix}-{env}-modelctl-*-location`` (and reading signing public
  keys) only in the registered location accounts or the configured Organization;
* the location worker (two-minute schedule) and the status verifier, each with an exact role;
* the ``modelctl-status-refused`` alarm.

With no registered account and no Organization, the location manager can assume nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aws_cdk import Aws, Duration, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns

from constants import ModelRuntime, ResourceNames
from constructs._cdk import Construct
from constructs.compute.lambda_profiles import LambdaProfiles

__all__ = ["ModelLocationsHome", "ModelLocationsHomeProps"]

#: The status detail types and source (``backend/.../state/status_bus.py``).
STATUS_SOURCE = "media-lake.modelctl"
STATUS_DETAIL_TYPES = [
    "ModelDeploymentObserved",
    "ModelReplicaObserved",
    "ModelLocationHealth",
    "ModelCleanupVerified",
]


@dataclass
class ModelLocationsHomeProps:
    prefix: str
    environment: str
    factory: Any
    runtime_asset: str
    models_runtime_layer: lambda_.ILayerVersion
    table_name: str
    kms_key_arn: str
    event_bus_name: str
    alarm_topic: sns.ITopic
    gateway_invoker_parameter: str
    #: Home ``modelctl-artifacts``: replica sources and the replicator's results.
    artifacts_bucket_name: str = ""
    location_accounts: tuple[str, ...] = ()
    location_organization_id: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


class ModelLocationsHome(Construct):
    def __init__(self, scope: Construct, construct_id: str, props: ModelLocationsHomeProps):
        super().__init__(scope, construct_id)
        self._p = props
        prefix, env = props.prefix, props.environment
        self._name = lambda short: ModelRuntime.name(short, env, prefix)  # noqa: E731
        acct, region, part = Aws.ACCOUNT_ID, Aws.REGION, Aws.PARTITION
        self._arn = lambda svc, res, r=region: f"arn:{part}:{svc}:{r}:{acct}:{res}"  # noqa: E731
        self._table_arn = self._arn("dynamodb", f"table/{props.table_name}")
        self._config_table = ResourceNames.table_name("config", env, prefix)
        self._config_arn = self._arn("dynamodb", f"table/{self._config_table}")
        self.status_bus_name = self._name(ModelRuntime.STATUS_BUS)
        self.status_bus_arn = self._arn("events", f"event-bus/{self.status_bus_name}")
        self._satellite_manager = f"{prefix}-{env}-satellite-manager"
        self._manager_role_name = self._name(ModelRuntime.LOCATION_MANAGER_ROLE)
        self._manager_role_arn = f"arn:{part}:iam::{acct}:role/{self._manager_role_name}"

        # Home's shared artifact bucket (layers, connectors): the satellite manager copies the
        # location code from here into each satellite's artifact bucket (``sync_artifacts``).
        self.code_artifact_bucket = ResourceNames.bucket_name(
            "layer-artifacts",
            props.environment,
            props.prefix,
            account_id=Stack.of(self).account,
            region=Stack.of(self).region,
        )
        self.replicator_project = self._name(ModelRuntime.REPLICATOR_PROJECT)
        self._replicator_arn = (
            f"arn:{Aws.PARTITION}:codebuild:{Aws.REGION}:{Aws.ACCOUNT_ID}:"
            f"project/{self.replicator_project}"
        )
        self._replica_results = (
            f"arn:{Aws.PARTITION}:s3:::{props.artifacts_bucket_name}/models-staging/replicas/*"
        )
        self.boundary = self._create_boundary()
        iam.PermissionsBoundary.of(self).apply(self.boundary)

        self.status_bus = events.EventBus(self, "StatusBus", event_bus_name=self.status_bus_name)
        self.worker_role = self._role("LocationsWorkerRole", ModelRuntime.LOCATIONS_WORKER_ROLE)
        self.verifier_role = self._role("StatusVerifierRole", ModelRuntime.STATUS_VERIFIER_ROLE)
        self.manager_role = self._create_location_manager()
        self._grant_worker()
        self._grant_verifier()
        self.worker = self._function(
            "LocationsWorkerFn",
            ModelRuntime.LOCATIONS_FUNCTION,
            ModelRuntime.LOCATIONS_HANDLER,
            self.worker_role,
            "Provisions, probes and decommissions runtime-model locations",
            {
                "CONFIG_TABLE_NAME": self._config_table,
                "SATELLITE_MANAGER_FUNCTION": self._satellite_manager,
                "LOCATION_MANAGER_ROLE_ARN": self._manager_role_arn,
                "STATUS_BUS_NAME": self.status_bus_name,
                "STATUS_BUS_ARN": self.status_bus_arn,
                "HOME_ACCOUNT_ID": acct,
                "HOME_REGION": region,
                "GATEWAY_INVOKER_PARAMETER": props.gateway_invoker_parameter,
                "CODE_ARTIFACT_BUCKET": self.code_artifact_bucket,
                "ARTIFACTS_BUCKET": props.artifacts_bucket_name,
                "REPLICATOR_PROJECT": self.replicator_project,
            },
        )
        self.verifier = self._function(
            "StatusVerifierFn",
            ModelRuntime.STATUS_VERIFIER_FUNCTION,
            ModelRuntime.STATUS_VERIFIER_HANDLER,
            self.verifier_role,
            "Verifies signed location status against pinned keys",
            {"CONFIG_TABLE_NAME": self._config_table},
        )
        events.Rule(
            self,
            "LocationsTickRule",
            rule_name=self._name(ModelRuntime.LOCATIONS_RULE),
            description="Advance every runtime-model location one step",
            schedule=events.Schedule.rate(Duration.minutes(ModelRuntime.LOCATIONS_RATE_MINUTES)),
            targets=[
                targets.LambdaFunction(
                    self.worker.function,
                    event=events.RuleTargetInput.from_object({"action": "tick"}),
                )
            ],
        )
        events.Rule(
            self,
            "StatusVerifyRule",
            rule_name=self._name(ModelRuntime.STATUS_RULE),
            event_bus=self.status_bus,
            description="Signed location status to the verifier",
            event_pattern=events.EventPattern(
                source=[STATUS_SOURCE], detail_type=STATUS_DETAIL_TYPES
            ),
            targets=[targets.LambdaFunction(self.verifier.function)],
        )
        self.alarm = cloudwatch.Alarm(
            self,
            "AlarmStatusRefused",
            alarm_name=self._name(ModelRuntime.STATUS_REFUSED_ALARM),
            alarm_description="Runtime models: a location status event was refused",
            metric=cloudwatch.Metric(
                namespace=ModelRuntime.METRICS_NAMESPACE,
                metric_name=ModelRuntime.METRIC_STATUS_REFUSALS,
                dimensions_map={"service": ModelRuntime.METRICS_SERVICE},
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarm.add_alarm_action(cloudwatch_actions.SnsAction(props.alarm_topic))

    # ── boundary ─────────────────────────────────────────────────────────

    def _create_boundary(self) -> iam.ManagedPolicy:
        """The ceiling of the three location-home roles: the union of their grants only."""
        p = self._p
        name = self._name(ModelRuntime.LOCATION_HOME_BOUNDARY)
        part = Aws.PARTITION
        location_roles = f"arn:{part}:iam::*:role/{p.prefix}-{p.environment}-modelctl-*-location"
        return iam.ManagedPolicy(
            self,
            "LocationHomeBoundary",
            managed_policy_name=name,
            description="Ceiling for the home location worker, manager and verifier",
            statements=[
                iam.PolicyStatement(
                    actions=[
                        "dynamodb:*Item",
                        "dynamodb:Query",
                        "dynamodb:DescribeTable",
                    ],
                    resources=[f"{self._table_arn}*", self._config_arn],
                ),
                iam.PolicyStatement(
                    actions=[
                        "kms:Decrypt",
                        "kms:Encrypt",
                        "kms:GenerateDataKey*",
                        "kms:DescribeKey",
                    ],
                    resources=[p.kms_key_arn],
                ),
                iam.PolicyStatement(actions=["kms:GetPublicKey"], resources=["*"]),
                iam.PolicyStatement(
                    actions=["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"],
                    resources=[self._manager_role_arn, location_roles],
                ),
                iam.PolicyStatement(
                    actions=["lambda:InvokeFunction"],
                    resources=[self._arn("lambda", f"function:{self._satellite_manager}")],
                ),
                iam.PolicyStatement(
                    actions=[
                        "events:PutPermission",
                        "events:RemovePermission",
                        "events:DescribeEventBus",
                    ],
                    resources=[self.status_bus_arn],
                ),
                iam.PolicyStatement(
                    actions=["events:PutEvents"],
                    resources=[self._arn("events", f"event-bus/{p.event_bus_name}")],
                ),
                iam.PolicyStatement(
                    actions=["codebuild:StartBuild", "codebuild:BatchGetBuilds"],
                    resources=[self._replicator_arn],
                ),
                iam.PolicyStatement(actions=["s3:GetObject"], resources=[self._replica_results]),
                iam.PolicyStatement(
                    actions=["s3:ListBucket"],
                    resources=[f"arn:{Aws.PARTITION}:s3:::{p.artifacts_bucket_name}"],
                ),
                iam.PolicyStatement(
                    actions=["s3:PutObject"],
                    resources=[
                        f"arn:aws:s3:::{self.code_artifact_bucket}/"
                        f"{ModelRuntime.LOCATION_CODE_PREFIX}*"
                    ],
                ),
                iam.PolicyStatement(
                    actions=["ssm:GetParameter"],
                    resources=[self._arn("ssm", f"parameter{p.gateway_invoker_parameter}")],
                ),
                iam.PolicyStatement(
                    actions=[
                        "logs:CreateLog*",
                        "logs:PutLogEvents",
                        "cloudwatch:PutMetricData",
                        "xray:Put*",
                    ],
                    resources=["*"],
                ),
                iam.PolicyStatement(
                    sid="DenyIam",
                    effect=iam.Effect.DENY,
                    actions=["iam:*"],
                    resources=["*"],
                ),
            ],
        )

    # ── roles ────────────────────────────────────────────────────────────

    def _role(self, construct_id: str, short: str) -> iam.Role:
        role = iam.Role(
            self,
            construct_id,
            role_name=self._name(short),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="Logs",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                resources=["*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="Tracing",
                actions=["xray:PutTraceSegments", "xray:PutTelemetryRecords"],
                resources=["*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="Metrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {"cloudwatch:namespace": ModelRuntime.METRICS_NAMESPACE}
                },
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="Audit",
                actions=["events:PutEvents"],
                resources=[self._arn("events", f"event-bus/{self._p.event_bus_name}")],
            )
        )
        return role

    def location_manager_statements(self) -> list[iam.PolicyStatement]:
        """``location_trust.location_manager_policy`` plus reading signing public keys."""
        p = self._p
        if p.location_organization_id:
            condition = {"StringEquals": {"aws:ResourceOrgID": p.location_organization_id}}
        elif p.location_accounts:
            condition = {"StringEquals": {"aws:ResourceAccount": sorted(set(p.location_accounts))}}
        else:
            return []
        return [
            iam.PolicyStatement(
                sid="AssumeModelLocationRoles",
                actions=["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
                resources=[
                    f"arn:{Aws.PARTITION}:iam::*:role/{p.prefix}-{p.environment}-modelctl-*-location"
                ],
                conditions=condition,
            ),
            iam.PolicyStatement(
                sid="ReadSigningPublicKeys",
                actions=["kms:GetPublicKey"],
                resources=[f"arn:{Aws.PARTITION}:kms:*:*:key/*"],
                conditions=condition,
            ),
        ]

    def _create_location_manager(self) -> iam.Role:
        worker = iam.ArnPrincipal(self.worker_role.role_arn)
        role = iam.Role(
            self,
            "LocationManagerRole",
            role_name=self._manager_role_name,
            assumed_by=worker,
            max_session_duration=Duration.hours(1),
            description="Home's only path into a location's model location role",
        )
        role.assume_role_policy.add_statements(
            iam.PolicyStatement(
                actions=["sts:SetSourceIdentity"],
                principals=[worker],
                conditions={"StringLike": {"sts:SourceIdentity": "system.*"}},
            )
        )
        statements = self.location_manager_statements()
        if statements:
            iam.Policy(
                self,
                "LocationManagerPolicy",
                policy_name="location-manager",
                roles=[role],
                statements=statements,
            )
        return role

    def _table_statements(self, sid: str, actions: list[str]) -> list[iam.PolicyStatement]:
        return [
            iam.PolicyStatement(sid=sid, actions=actions, resources=[self._table_arn]),
            iam.PolicyStatement(
                sid=f"{sid}Key",
                actions=["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources=[self._p.kms_key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"dynamodb.{Aws.REGION}.amazonaws.com"}
                },
            ),
        ]

    def _platform_satellites(self, actions: list[str]) -> iam.PolicyStatement:
        return iam.PolicyStatement(
            sid="PlatformSatellites",
            actions=actions,
            resources=[self._config_arn],
            conditions={"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["TENANT#PLATFORM"]}},
        )

    def _grant_worker(self) -> None:
        role = self.worker_role
        for st in self._table_statements(
            "RuntimeTable",
            [
                "dynamodb:GetItem",
                "dynamodb:PutItem",
                "dynamodb:DeleteItem",
                "dynamodb:Query",
                "dynamodb:ConditionCheckItem",
            ],
        ):
            role.add_to_policy(st)
        role.add_to_policy(
            self._platform_satellites(
                ["dynamodb:Query", "dynamodb:UpdateItem", "dynamodb:ConditionCheckItem"]
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="AssumeLocationManager",
                actions=["sts:AssumeRole", "sts:SetSourceIdentity"],
                resources=[self._manager_role_arn],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="SatelliteManager",
                actions=["lambda:InvokeFunction"],
                resources=[self._arn("lambda", f"function:{self._satellite_manager}")],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="StatusBusPolicy",
                actions=[
                    "events:PutPermission",
                    "events:RemovePermission",
                    "events:DescribeEventBus",
                ],
                resources=[self.status_bus_arn],
            )
        )
        # Replica polling lists a location's replicas through the location index.
        role.add_to_policy(
            iam.PolicyStatement(
                sid="LocationIndex",
                actions=["dynamodb:Query"],
                resources=[f"{self._table_arn}/index/location-index"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="RunReplicator",
                actions=["codebuild:StartBuild", "codebuild:BatchGetBuilds"],
                resources=[self._replicator_arn],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadReplicaResults",
                actions=["s3:GetObject"],
                resources=[self._replica_results],
            )
        )
        # A run that stopped before writing its result must read as NoSuchKey, not AccessDenied.
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ListReplicaResults",
                actions=["s3:ListBucket"],
                resources=[f"arn:{Aws.PARTITION}:s3:::{self._p.artifacts_bucket_name}"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReplicaResultsKey",
                actions=["kms:Decrypt"],
                resources=[self._p.kms_key_arn],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{Aws.REGION}.amazonaws.com"}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="PublishLocationCode",
                actions=["s3:PutObject"],
                resources=[
                    f"arn:aws:s3:::{self.code_artifact_bucket}/{ModelRuntime.LOCATION_CODE_PREFIX}*"
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="GatewayInvoker",
                actions=["ssm:GetParameter"],
                resources=[self._arn("ssm", f"parameter{self._p.gateway_invoker_parameter}")],
            )
        )

    def _grant_verifier(self) -> None:
        role = self.verifier_role
        for st in self._table_statements(
            "RuntimeTable", ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"]
        ):
            role.add_to_policy(st)
        role.add_to_policy(self._platform_satellites(["dynamodb:Query"]))

    def _function(
        self,
        construct_id: str,
        short: str,
        handler: str,
        role: iam.Role,
        description: str,
        env: dict[str, str],
    ):
        p = self._p
        return p.factory.worker_function(
            construct_id,
            entry=p.runtime_asset,
            handler=handler,
            layers_extra=[p.models_runtime_layer],
            function_name=ModelRuntime.function_name(short),
            description=description,
            profile=LambdaProfiles.BACKGROUND,
            execution_role=role,
            environment_variables={
                "MODELS_RUNTIME_TABLE_NAME": p.table_name,
                "RESOURCE_PREFIX": p.prefix,
                "ENVIRONMENT": p.environment,
                **env,
            },
        )
