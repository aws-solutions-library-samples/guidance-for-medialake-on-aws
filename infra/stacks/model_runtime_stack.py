"""``ModelRuntimeStack`` — the runtime-model control plane.

Every model resource comes from here: the CDK model stacks (``AudioModelsStack``,
``OnnxRuntimeStack``, ``IntentRouterStack``) were deleted in tasks 1.9 and 4.4.

What it owns:

* the ``models-runtime`` table, built from the backend's ``TABLE_DEFINITION`` so CDK and
  the moto tests cannot drift (keys are never redeclared here);
* the ``modelctl-images`` repository and the ``modelctl-artifacts`` bucket;
* ``modelctl-runtime-boundary``, attached to every IAM role this stack creates;
* the shared ``modelctl-sagemaker-async-exec`` role (F5);
* the restricted S3 gateway endpoint on the isolated model route tables (none when
  ``models_use_private_subnets`` puts models in the private subnets);
* the shared async SNS topics, the endpoint-state EventBridge rule and the empty Hub
  import secret;
* the ``deploy_model`` worker with the SageMaker-driver IAM, bundled from the ``runtime`` package
, its 15-minute reconcile schedule and the alarms on its gauges;
* the custom resource that writes ``LOCATION#home``;
* the ``modelctl-api`` Lambda at the nested ``/models/runtime`` resources (correction 148);
* the ``modelctl-build`` state machine: the resolver, the arm64/amd64 image
  projects (``startBuild.sync``, static role), the role manager and the per-run
  ``serviceRoleOverride`` staging project, and the finalizer that verifies, records
  receipts, deletes the run's role and hands Deployments to the worker.

What it never owns: a SageMaker model, endpoint config or endpoint. Those are created at
runtime by the worker under ``{prefix}-{env}-model-*`` and registered for teardown;
every CDK-owned name here is ``{prefix}-{env}-modelctl-*``.

Cross-stack values arrive through SSM (core network and KMS key from ``CoreStack``,
bucket names from ``DataPlaneStack``, REST API and authorizer from ``ApiStack``, and the
``/models`` resource id from ``ModelsServiceStack``). ``ModelsServiceStack`` never
depends on this stack.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar

from aws_cdk import (
    Annotations,
    ArnFormat,
    Aws,
    CustomResource,
    Duration,
    Fn,
    RemovalPolicy,
    SecretValue,
    Stack,
)
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks

from constants import (
    CloudWatch,
    CodeBuild,
    LambdaLayers,
    ModelRuntime,
    PlatformBuckets,
    ResourceNames,
    SSMPaths,
)
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.model_runtime_asset import (
    model_build_source_dir,
    model_runtime_asset_dir,
)
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core.encrypted_topic import EncryptedTopic
from constructs.core.managed_queue import import_alarm_topic
from constructs.core.policy_names import replacement_safe_policy_name
from constructs.core.s3_grants import outside_platform_buckets
from constructs.core.vpc_import import core_model_subnet_attributes
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import (
    DynamoDBTable,
    DynamoDBTableProps,
    EncryptionType,
    GSIConfig,
    ProjectionType,
)
from constructs.domain.model_locations_home import ModelLocationsHome, ModelLocationsHomeProps
from constructs.edge.rest_api import BaseApiGateway
from repo_paths import REPO_ROOT, repo_path

#: The backend's single source of the table definition (stdlib only, loadable by path).
TABLE_SCHEMA_PATH = (
    REPO_ROOT / "backend" / "src" / "models" / "runtime" / "infra" / "table_schema.py"
)

#: The modelctl-api and deploy_model asset is the staged ``runtime`` package plus the
#: bundled driver registry (:mod:`constructs.compute.model_runtime_asset`). The packages
#: use relative imports up to ``runtime`` (``from ..driver_registry import ...``), so the
#: asset root holds ``runtime/`` and the handler is ``runtime.api.handler.handler`` — an
#: asset of ``runtime/api`` alone would fail every cold start with a relative-import error.
API_HANDLER = "runtime.api.handler.handler"

#: The deps-only layer both runtime Lambdas carry (PyYAML + jsonschema, task 1.1b).
MODELS_RUNTIME_LAYER = "models-runtime"

HOME_LOCATION_ENTRY = ("infra", "custom_resources", "write_home_location")

#: The ``modelctl-build`` execution input (``backend/.../workers/build_events.py``).
_BUILD_REQUEST_FIELDS = (
    "installationId",
    "version",
    "profile",
    "imageKeys",
    "runId",
    "deploymentIds",
    "operation",
)

#: Exactly what the build-role manager does to an ephemeral ``modelctl-build-*`` role
#: never PassRole/AssumeRole, never a boundary change.
_BUILD_ROLE_ACTIONS = (
    "iam:CreateRole",
    "iam:PutRolePolicy",
    "iam:DeleteRolePolicy",
    "iam:DeleteRole",
    "iam:GetRole",
    "iam:TagRole",
)

_ATTRIBUTE_TYPES = {
    "S": dynamodb.AttributeType.STRING,
    "N": dynamodb.AttributeType.NUMBER,
    "B": dynamodb.AttributeType.BINARY,
}
_PROJECTIONS = {
    "ALL": ProjectionType.ALL,
    "KEYS_ONLY": ProjectionType.KEYS_ONLY,
    "INCLUDE": ProjectionType.INCLUDE,
}


def load_table_schema() -> ModuleType:
    """Load ``backend/.../table_schema.py`` by path (it imports only the stdlib)."""
    spec = importlib.util.spec_from_file_location("_models_runtime_table_schema", TABLE_SCHEMA_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the models-runtime table schema at {TABLE_SCHEMA_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def table_props_from_definition(definition: dict[str, Any]) -> dict[str, Any]:
    """Translate the boto3 ``CreateTable`` dict into ``DynamoDBTableProps`` key fields.

    Refuses anything it cannot express faithfully rather than approximating it, so a
    schema change that CDK would silently drop fails synth instead.
    """
    if definition.get("BillingMode") != "PAY_PER_REQUEST":
        raise ValueError("models-runtime must be PAY_PER_REQUEST (DynamoDBTable is on-demand)")
    types = {a["AttributeName"]: a["AttributeType"] for a in definition["AttributeDefinitions"]}

    def _keys(schema: list[dict[str, str]]) -> tuple[str, str | None]:
        by_type = {k["KeyType"]: k["AttributeName"] for k in schema}
        if set(by_type) - {"HASH", "RANGE"} or "HASH" not in by_type:
            raise ValueError(f"unsupported key schema {schema}")
        return by_type["HASH"], by_type.get("RANGE")

    pk, sk = _keys(definition["KeySchema"])
    gsis: list[GSIConfig] = []
    for index in definition.get("GlobalSecondaryIndexes", []):
        gpk, gsk = _keys(index["KeySchema"])
        projection = index["Projection"]
        gsis.append(
            GSIConfig(
                index_name=index["IndexName"],
                partition_key_name=gpk,
                partition_key_type=_ATTRIBUTE_TYPES[types[gpk]],
                # "" (not None) means "no sort key": GSIConfig defaults None to
                # "{index}SK", which would invent a key the schema does not have.
                sort_key_name=gsk or "",
                sort_key_type=_ATTRIBUTE_TYPES[types[gsk]]
                if gsk
                else dynamodb.AttributeType.STRING,
                projection_type=_PROJECTIONS[projection["ProjectionType"]],
                non_key_attributes=list(projection.get("NonKeyAttributes") or []) or None,
            )
        )
    ttl = definition.get("TimeToLiveSpecification") or {}
    return {
        "partition_key_name": pk,
        "partition_key_type": _ATTRIBUTE_TYPES[types[pk]],
        "sort_key_name": sk,
        "sort_key_type": _ATTRIBUTE_TYPES[types[sk]] if sk else dynamodb.AttributeType.STRING,
        "global_secondary_indexes": gsis,
        "time_to_live_attribute": ttl.get("AttributeName") if ttl.get("Enabled") else None,
    }


def validate_name_segments(resource_prefix: str, environment: str) -> None:
    """Refuse a prefix or environment SageMaker's lowercased ARNs would not match."""
    for label, value in (("resource_prefix", resource_prefix), ("environment", environment)):
        if not ModelRuntime.NAME_SEGMENT_PATTERN.match(value or ""):
            raise ValueError(
                f"ModelRuntimeStack: {label} {value!r} must match "
                f"{ModelRuntime.NAME_SEGMENT_PATTERN.pattern} (design §9.8): SageMaker "
                "lowercases resource names in ARNs, so the worker's name-scoped IAM would "
                "not match the resources it creates."
            )


def registry_acceptance(registry_path: Path | None = None) -> dict[str, str]:
    """``{driver id: acceptance state}`` from the trusted registry."""
    import yaml  # noqa: PLC0415 — synth-time only

    from constructs.compute.model_runtime_asset import REGISTRY_DIR  # noqa: PLC0415

    path = registry_path or REGISTRY_DIR / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {d["id"]: d["acceptance"] for d in raw["drivers"]}


def home_enabled_drivers(
    environment: str,
    experimental_drivers: tuple[str, ...],
    acceptance: dict[str, str] | None = None,
) -> list[str]:
    """Drivers the home location lists.

    An ``accepted`` candidate is listed everywhere. An ``experimental`` one is listed only
    in a nonprod environment whose ``experimental_drivers`` names it. Anything else is
    never listed. ``sagemaker-async`` is always accepted.
    """
    states = acceptance if acceptance is not None else registry_acceptance()
    production = environment in ModelRuntime.PRODUCTION_ENVIRONMENTS
    return [
        d
        for d in ModelRuntime.HOME_DRIVER_CANDIDATES
        if states.get(d) == "accepted"
        or (states.get(d) == "experimental" and not production and d in experimental_drivers)
    ]


@dataclass
class ModelRuntimeStackProps:
    """Properties for :class:`ModelRuntimeStack`.

    Attributes:
        resource_prefix: Resource prefix; lowercase ``[a-z0-9-]``.
        environment: Deployment environment; lowercase ``[a-z0-9-]``.
        event_bus_name: Platform bus, injected as ``EVENT_BUS_NAME`` by the factory.
        log_retention: Lambda log retention; ``None`` uses the platform default.
        removal_policy: For the artifact bucket, repository and table. ``DESTROY``
            (the platform default) everywhere; the artifact bucket and repository hold
            only reproducible content, so they are emptied on delete.
        experimental_drivers: ``models.runtime.experimental_drivers`` — nonprod only.
        residency_jurisdictions: ``models.runtime.home_location.residency.jurisdictions``.
        residency_tags: ``models.runtime.home_location.residency.tags``.
        deploy_api: Mount ``modelctl-api`` on the shared REST API.
    """

    resource_prefix: str
    environment: str
    event_bus_name: str = ""
    log_retention: logs.RetentionDays | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    experimental_drivers: tuple[str, ...] = ()
    #: ``models.huggingface.admin_import``: Hub repositories outside the catalog.
    hub_admin_import: bool = False
    residency_jurisdictions: tuple[str, ...] = ()
    residency_tags: tuple[str, ...] = ()
    deploy_api: bool = True
    #: ``models.runtime.locations.accounts``: accounts the location manager may enter.
    location_accounts: tuple[str, ...] = ()
    #: ``models.runtime.locations.organization_id``: replaces the account list when set.
    location_organization_id: str | None = None
    #: ``network.existing_vpc.models_use_private_subnets``: the model subnets are the
    #: private subnets, whose route tables already carry (or may carry) the general S3
    #: gateway endpoint, and a route table takes one S3 gateway endpoint. So no
    #: restricted endpoint is created; the model security group still limits egress to
    #: HTTPS to S3.
    models_use_private_subnets: bool = False


class ModelRuntimeStack(Stack):
    """The runtime-model control plane: storage, roles, network, worker, API."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ModelRuntimeStackProps,
        **kwargs: Any,
    ) -> None:
        # Before anything is declared: every name and IAM pattern below depends on it.
        validate_name_segments(props.resource_prefix, props.environment)
        super().__init__(scope, construct_id, **kwargs)
        self._props = props
        prefix, env = props.resource_prefix, props.environment
        self._prefix, self._env = prefix, env
        if env in ModelRuntime.PRODUCTION_ENVIRONMENTS and props.experimental_drivers:
            # Dropped, not refused: one config file may serve nonprod and production.
            Annotations.of(self).add_warning_v2(
                "modelruntime:experimental-drivers-ignored-in-prod",
                f"models.runtime.experimental_drivers {list(props.experimental_drivers)} is "
                f"ignored in production environment {env!r} (design §19.1).",
            )

        # ── Imports (SSM, deploy-time) ─────────────────────────────────
        self._kms_key = kms.Key.from_key_arn(
            self,
            "CoreKey",
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.core_kms_key_arn(prefix, env)
            ),
        )
        self._network = core_model_subnet_attributes(self, resource_prefix=prefix, environment=env)
        self._pipeline_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(prefix, env)
        )
        self._derived_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.derived_bucket_name(prefix, env)
        )

        # Names are computed, not taken from resource attributes, so the boundary and the
        # roles can reference everything without creating dependency cycles.
        self._table_name = ResourceNames.table_name(ModelRuntime.TABLE_NAME, env, prefix)
        self._repository_name = ModelRuntime.name(ModelRuntime.IMAGES_REPOSITORY, env, prefix)
        self._success_topic_name = ModelRuntime.name(ModelRuntime.ASYNC_SUCCESS_TOPIC, env, prefix)
        self._failure_topic_name = ModelRuntime.name(ModelRuntime.ASYNC_FAILURE_TOPIC, env, prefix)
        self._exec_role_name = ModelRuntime.name(
            ModelRuntime.SAGEMAKER_ASYNC_EXEC_ROLE, env, prefix
        )
        self._lambda_exec_role_name = ModelRuntime.name(
            ModelRuntime.LAMBDA_CONTAINER_EXEC_ROLE, env, prefix
        )
        self._boundary_name = ModelRuntime.name(ModelRuntime.RUNTIME_BOUNDARY, env, prefix)
        self._runtime_prefix = ModelRuntime.runtime_name_prefix(env, prefix)

        # ── Storage, images, topics ────────────────────────────────────
        self._create_table()
        self._create_repository()
        self._create_artifacts_bucket()
        self._create_topics()

        # ── Permissions boundary (before any role) ─────────────────────
        self._boundary = self._create_boundary()
        # Every role in this stack — explicit or created by CDK for a Lambda, a custom
        # resource provider or the bucket's auto-delete handler — carries it.
        iam.PermissionsBoundary.of(self).apply(self._boundary)

        # ── Shared SageMaker async execution role (F5) ────────────
        self._exec_role = self._create_sagemaker_exec_role()
        # ── Shared lambda-container execution role ─────
        self._lambda_exec_role = self._create_lambda_exec_role()

        # ── Network: the restricted S3 gateway endpoint ──────────
        # Not with shared private subnets: see ModelRuntimeStackProps.
        self._s3_endpoint = (
            None if props.models_use_private_subnets else self._create_restricted_s3_endpoint()
        )

        # ── Hub import secret ──────────────────────────────────
        self._hub_secret = secretsmanager.Secret(
            self,
            "HubImportSecret",
            secret_name=self._hub_secret_name,
            description=(
                "Deployment-scoped Hugging Face Hub import token (R14.1). EMPTY by default: "
                "CDK writes only an empty JSON object, and an administrator sets the token "
                "when Hub import is enabled. Never read by a model execution role."
            ),
            encryption_key=self._kms_key,
            # Not a secret: the placeholder value is an empty JSON object, so nothing
            # sensitive is rendered into the template (and no random value is generated
            # that an operator might mistake for a real token).
            secret_string_value=SecretValue.unsafe_plain_text("{}"),
            removal_policy=RemovalPolicy.DESTROY,
        )

        # ── Lambdas ────────────────────────────────────────────────────
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=env,
                resource_prefix=prefix,
                event_bus_name=props.event_bus_name,
                log_retention=(
                    props.log_retention
                    or CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)
                ),
            ),
        )
        # Both runtime Lambdas share one staged asset and one layer reference.
        self._runtime_asset = str(model_runtime_asset_dir())
        self._models_runtime_layer = self._lookup_models_runtime_layer()
        self._deploy_model = self._create_deploy_model_worker()
        self._endpoint_rule = events.Rule(
            self,
            "EndpointStateChangeRule",
            rule_name=ModelRuntime.name(ModelRuntime.ENDPOINT_STATE_RULE, env, prefix),
            description=(
                "SageMaker endpoint state changes for this deployment's runtime endpoints "
                f"({self._runtime_prefix}*) to the deploy_model worker"
            ),
            event_pattern=events.EventPattern(
                source=["aws.sagemaker"],
                detail_type=["SageMaker Endpoint State Change"],
                detail={"EndpointName": [{"prefix": self._runtime_prefix}]},
            ),
            targets=[targets.LambdaFunction(self._deploy_model.function)],
        )
        self._reconcile_rule = events.Rule(
            self,
            "ReconcileScheduleRule",
            rule_name=ModelRuntime.name(ModelRuntime.RECONCILE_RULE, env, prefix),
            description=(
                "The runtime-model reconcile job: deadlines, ready probes, "
                "capacity retries, gauges and orphan reports"
            ),
            schedule=events.Schedule.rate(Duration.minutes(ModelRuntime.RECONCILE_RATE_MINUTES)),
            targets=[
                targets.LambdaFunction(
                    self._deploy_model.function,
                    event=events.RuleTargetInput.from_object(dict(ModelRuntime.RECONCILE_INPUT)),
                )
            ],
        )
        self._alarms = self._create_alarms()
        self._home_location = self._create_home_location()
        # ── Home side of satellite locations ─────
        self._locations = ModelLocationsHome(
            self,
            "Locations",
            ModelLocationsHomeProps(
                prefix=prefix,
                environment=env,
                factory=self._factory,
                runtime_asset=self._runtime_asset,
                models_runtime_layer=self._models_runtime_layer,
                table_name=self._table_name,
                kms_key_arn=self._kms_key.key_arn,
                event_bus_name=props.event_bus_name,
                alarm_topic=import_alarm_topic(
                    self, "LocationsAlarmTopic", resource_prefix=prefix, environment=env
                ),
                gateway_invoker_parameter=SSMPaths.models_gateway_invoker_role_arn(prefix, env),
                artifacts_bucket_name=self._artifacts_bucket.bucket_name,
                location_accounts=tuple(props.location_accounts),
                location_organization_id=props.location_organization_id,
            ),
        )
        # Deployments outside home run their drivers through the location worker.
        locations_fn = ModelRuntime.name(ModelRuntime.LOCATIONS_FUNCTION, env, prefix)
        self._deploy_model.function.add_environment("MODELCTL_LOCATIONS_FUNCTION", locations_fn)
        self._deploy_model.add_to_role_policy(
            iam.PolicyStatement(
                sid="RunLocationDrivers",
                actions=["lambda:InvokeFunction"],
                resources=[self._arn("lambda", f"function:{locations_fn}")],
            )
        )
        # ── Build on install ─────────────────────
        self._create_build_workflow()

        self._api: ApiLambdaConstruct | None = None
        if props.deploy_api:
            self._api = self._create_api()

    # ------------------------------------------------------------------
    # ARNs
    # ------------------------------------------------------------------

    @property
    def _hub_secret_name(self) -> str:
        return ModelRuntime.name(ModelRuntime.HUB_IMPORT_SECRET, self._env, self._prefix)

    def _arn(self, service: str, resource: str, *, region: bool = True) -> str:
        return (
            f"arn:{Aws.PARTITION}:{service}:{self.region if region else ''}:"
            f"{self.account}:{resource}"
        )

    @property
    def _event_bus_arn(self) -> str:
        return self._arn("events", f"event-bus/{self._props.event_bus_name}")

    @property
    def _table_arn(self) -> str:
        return self._arn("dynamodb", f"table/{self._table_name}")

    @property
    def _topic_arns(self) -> list[str]:
        return [
            self._arn("sns", self._success_topic_name),
            self._arn("sns", self._failure_topic_name),
        ]

    @property
    def _repository_arn(self) -> str:
        return self._arn("ecr", f"repository/{self._repository_name}")

    def _role_arn(self, name: str) -> str:
        return f"arn:{Aws.PARTITION}:iam::{self.account}:role/{name}"

    @property
    def _build_role_pattern(self) -> str:
        """``…:role/{prefix}-{env}-modelctl-build-*``: the ephemeral staging roles only."""
        return self._role_arn(
            f"{self._prefix}-{self._env}-{ModelRuntime.CONTROL_PLANE_SEGMENT}-"
            f"{ModelRuntime.BUILD_ROLE_SEGMENT}*"
        )

    #: ``logs.RetentionDays`` member → CloudWatch Logs days (``INFINITE`` is not offered to
    #: runtime functions: their logs follow the platform's bounded default instead).
    _RETENTION_DAYS: ClassVar[dict[str, int]] = {
        "ONE_DAY": 1, "THREE_DAYS": 3, "FIVE_DAYS": 5, "ONE_WEEK": 7, "TWO_WEEKS": 14,
        "ONE_MONTH": 30, "TWO_MONTHS": 60, "THREE_MONTHS": 90, "FOUR_MONTHS": 120,
        "FIVE_MONTHS": 150, "SIX_MONTHS": 180, "ONE_YEAR": 365, "THIRTEEN_MONTHS": 400,
        "EIGHTEEN_MONTHS": 545, "TWO_YEARS": 731, "THREE_YEARS": 1096, "FIVE_YEARS": 1827,
        "SIX_YEARS": 2192, "SEVEN_YEARS": 2557, "EIGHT_YEARS": 2922, "NINE_YEARS": 3288,
        "TEN_YEARS": 3653,
    }  # fmt: skip

    @property
    def _log_retention_days(self) -> int:
        """The deployment's Lambda log retention, as the driver's ``PutRetentionPolicy`` days."""
        chosen = self._props.log_retention
        if chosen is None:
            return CloudWatch.DEFAULT_RETENTION_DAYS
        return self._RETENTION_DAYS.get(str(chosen.value), CloudWatch.DEFAULT_RETENTION_DAYS)

    @property
    def _runtime_function_arns(self) -> list[str]:
        """Runtime functions and every qualifier (version, the ``live`` alias)."""
        return [self._arn("lambda", f"function:{self._runtime_prefix}*")]

    @property
    def _runtime_log_group_arns(self) -> list[str]:
        """The ``lambda-container`` functions' own log groups, with and without ``:*``."""
        group = self._arn("logs", f"log-group:{self._runtime_prefix}*")
        return [group, f"{group}:*"]

    def _endpoint_log_group_arns(self) -> list[str]:
        """``/aws/sagemaker/Endpoints/<prefix>*``: SageMaker's log groups for our endpoints."""
        group = self._arn("logs", f"log-group:/aws/sagemaker/Endpoints/{self._runtime_prefix}*")
        return [group, f"{group}:*"]

    def _sagemaker_arns(self, *types: str) -> list[str]:
        return [self._arn("sagemaker", f"{t}/{self._runtime_prefix}*") for t in types]

    @staticmethod
    def _bucket_arns(name: str) -> list[str]:
        return [f"arn:{Aws.PARTITION}:s3:::{name}", f"arn:{Aws.PARTITION}:s3:::{name}/*"]

    def _via(self, *services: str) -> dict[str, Any]:
        return {
            "StringEquals": {
                "kms:ViaService": [f"{s}.{self.region}.amazonaws.com" for s in services]
            }
        }

    @property
    def _slr_resources(self) -> dict[str, str]:
        base = f"arn:{Aws.PARTITION}:iam::{self.account}:role/aws-service-role"
        return {
            ModelRuntime.SAGEMAKER_INFERENCE_SERVICE: (
                f"{base}/{ModelRuntime.SAGEMAKER_INFERENCE_SERVICE}/*"
            ),
            ModelRuntime.SAGEMAKER_AUTOSCALING_SERVICE: (
                f"{base}/{ModelRuntime.SAGEMAKER_AUTOSCALING_SERVICE}/*"
            ),
        }

    # ------------------------------------------------------------------
    # Storage
    # ------------------------------------------------------------------

    def _create_table(self) -> None:
        schema = load_table_schema()
        if schema.TABLE_BASE_NAME != ModelRuntime.TABLE_NAME:
            raise ValueError(
                f"table_schema.TABLE_BASE_NAME {schema.TABLE_BASE_NAME!r} != "
                f"ModelRuntime.TABLE_NAME {ModelRuntime.TABLE_NAME!r}"
            )
        prefix, env = self._prefix, self._env
        self._table_construct = DynamoDBTable(
            self,
            "ModelsRuntimeTable",
            props=DynamoDBTableProps(
                table_name=ModelRuntime.TABLE_NAME,
                environment=env,
                resource_prefix=prefix,
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=self._kms_key,
                point_in_time_recovery=True,
                removal_policy=self._props.removal_policy,
                # Publishes table-name / table-arn / gsi-names under this prefix;
                # SSMPaths.models_runtime_table_name is the table-name parameter.
                ssm_path_prefix=SSMPaths.models_runtime_ssm_prefix(prefix, env),
                **table_props_from_definition(schema.TABLE_DEFINITION),
            ),
        )
        self._table = self._table_construct.table

    def _create_repository(self) -> None:
        self._repository = ecr.Repository(
            self,
            "ImagesRepository",
            repository_name=self._repository_name,
            # A digest an ArtifactSet references must never be repointed or expired
            # Tags are immutable and only UNTAGGED images age out.
            image_tag_mutability=ecr.TagMutability.IMMUTABLE,
            image_scan_on_push=True,
            lifecycle_rules=[
                ecr.LifecycleRule(
                    rule_priority=1,
                    description="Expire untagged images only; tagged digests are never expired",
                    tag_status=ecr.TagStatus.UNTAGGED,
                    max_image_age=Duration.days(ModelRuntime.UNTAGGED_IMAGE_EXPIRY_DAYS),
                )
            ],
            # Every image is rebuilt from source, so the repository is emptied and
            # deleted with the stack; a retained one blocks the next create by name.
            removal_policy=RemovalPolicy.DESTROY,
            empty_on_delete=True,
        )
        # Model Lambdas pull through the Lambda service principal, not their execution
        # role: only this deployment's runtime functions may do so.
        self._repository.add_to_resource_policy(
            iam.PolicyStatement(
                sid="LambdaRuntimeModelImagePull",
                principals=[iam.ServicePrincipal("lambda.amazonaws.com")],
                actions=["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                conditions={
                    "StringLike": {
                        "aws:SourceArn": self._arn("lambda", f"function:{self._runtime_prefix}*")
                    },
                    "StringEquals": {"aws:SourceAccount": self.account},
                },
            )
        )

    def _create_artifacts_bucket(self) -> None:
        prefix, env = self._prefix, self._env
        destroy = self._props.removal_policy == RemovalPolicy.DESTROY
        self._artifacts_bucket = s3.Bucket(
            self,
            "ArtifactsBucket",
            bucket_name=ResourceNames.bucket_name(
                f"{ModelRuntime.CONTROL_PLANE_SEGMENT}-{ModelRuntime.ARTIFACTS_BUCKET}",
                env,
                prefix,
                account_id=self.account,
                region=self.region,
            ),
            versioned=True,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=self._kms_key,
            # No S3 Bucket Keys: the KMS encryption context must stay the object ARN so
            # a prefix condition on it is enforceable.
            bucket_key_enabled=False,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            # Only reproducible artifacts live here (never media or customer data), so an
            # approved teardown empties every version and the deterministic name can be
            # recreated. auto_delete_objects deletes object versions, not just current
            # objects, which is what a versioned bucket needs to be deletable.
            removal_policy=self._props.removal_policy,
            auto_delete_objects=destroy,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(
                        ModelRuntime.ABORT_MULTIPART_DAYS
                    ),
                ),
                s3.LifecycleRule(
                    id="ExpireStaging",
                    enabled=True,
                    prefix=ModelRuntime.STAGING_PREFIX,
                    expiration=Duration.days(ModelRuntime.STAGING_EXPIRATION_DAYS),
                ),
                # Current bundle versions have NO age-based expiry; only superseded
                # versions age out.
                s3.LifecycleRule(
                    id="ExpireNoncurrentVersions",
                    enabled=True,
                    noncurrent_version_expiration=Duration.days(
                        ModelRuntime.NONCURRENT_VERSION_EXPIRATION_DAYS
                    ),
                ),
            ],
        )
        # Refuse a PutObject that asks for another key or another encryption type.
        # Absent headers fall through to the bucket default (this key), so the
        # conditions are IfExists.
        self._artifacts_bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyOtherEncryption",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:PutObject"],
                resources=[self._artifacts_bucket.arn_for_objects("*")],
                conditions={
                    "StringNotEqualsIfExists": {
                        "s3:x-amz-server-side-encryption": "aws:kms",
                        "s3:x-amz-server-side-encryption-aws-kms-key-id": self._kms_key.key_arn,
                    }
                },
            )
        )

    def _create_topics(self) -> None:
        self._success_topic = EncryptedTopic(
            self,
            "AsyncSuccessTopic",
            topic_name=self._success_topic_name,
            display_name="Model runtime async inference success",
            master_key=self._kms_key,
        )
        self._failure_topic = EncryptedTopic(
            self,
            "AsyncFailureTopic",
            topic_name=self._failure_topic_name,
            display_name="Model runtime async inference failure",
            master_key=self._kms_key,
        )

    # ------------------------------------------------------------------
    # IAM
    # ------------------------------------------------------------------

    def _boundary_s3_resources(self) -> list[str]:
        """The platform buckets any model-runtime role may ever use, by name.

        Bucket-level, not per prefix: the boundary sits at IAM's 6,144-character limit.
        Each role's own policy names the prefixes (``_grant_runtime_io``, the build roles).
        """
        # No account segment, for the size limit: a same-named bucket of another account
        # is still out of reach without its own bucket policy.
        return [
            f"arn:aws:s3:::{self._prefix}-{self._env}-{name}-*"
            for name in ("modelctl-artifacts", "runtime-data", "derived")
        ]

    def _build_source_arns(self) -> list[str]:
        """The build-source asset's bucket and object (the CDK bootstrap assets bucket)."""
        # The CDK bootstrap assets bucket (any qualifier) and its objects in one short
        # pattern, read only, for the boundary's size limit; the roles name the one object.
        self._build_source_asset()
        return ["arn:aws:s3:::cdk-*-assets-*"]

    def _build_source_asset(self) -> s3_assets.Asset:
        """The SOURCE of both kinds of build, created on first use.

        Only the image and package trees, the staging script, the image registry and the
        two buildspecs. The boundary names it before the build workflow is built, so it
        is created by whichever reaches it first.
        """
        existing = getattr(self, "_build_source", None)
        if existing is None:
            existing = s3_assets.Asset(self, "ModelBuildSource", path=str(model_build_source_dir()))
            self._build_source = existing
        return existing

    def _grant_runtime_io(self, role: iam.IRole, sid_prefix: str) -> None:
        """A runtime model's data contract, by bucket and prefix.

        One shared role per runtime cannot isolate one model's prefixes from another's
        (which also covers ``reuses_outputs_from``), so the prefixes are per contract,
        not per model: async I/O under ``audio-models/<id>/async-*``, inputs under
        ``executions/``, the analysis master ``audio-normalize`` publishes
        (``tenant/{tenantId}/assets/...``) and the content-addressed weight bundles.

        Bucket-level ListBucket carries an ``s3:prefix`` condition with the same roots,
        so the role cannot enumerate agent runs, model output or webhook bodies in the
        runtime-data bucket. ``s3:ListBucketMultipartUploads`` is not granted: it does
        not support ``s3:prefix``, and nothing here lists uploads.
        """
        pipeline = f"arn:aws:s3:::{self._pipeline_bucket_name}"
        derived = f"arn:aws:s3:::{self._derived_bucket_name}"
        artifacts = self._artifacts_bucket.bucket_arn
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"{sid_prefix}ReadInputs",
                actions=["s3:GetObject"],
                resources=[
                    f"{pipeline}/audio-models/*/async-input/*",
                    f"{pipeline}/executions/*",
                    f"{derived}/tenant/*/assets/*",
                    f"{artifacts}/models/*",
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"{sid_prefix}WriteResults",
                actions=[
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:AbortMultipartUpload",
                ],
                resources=[
                    f"{pipeline}/audio-models/*/async-output/*",
                    f"{pipeline}/audio-models/*/async-failure/*",
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"{sid_prefix}ListOwnPrefixes",
                actions=["s3:ListBucket"],
                resources=[pipeline, derived, artifacts],
                conditions={
                    "StringLike": {
                        "s3:prefix": ["audio-models/*", "executions/*", "tenant/*", "models/*"]
                    }
                },
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"{sid_prefix}BucketLocation",
                actions=["s3:GetBucketLocation"],
                resources=[pipeline, derived, artifacts],
            )
        )

    def _create_boundary(self) -> iam.ManagedPolicy:
        """``modelctl-runtime-boundary``: the ceiling for every role this stack creates.

        A boundary only limits; each role's own policy still has to grant. So the Allow
        statements are the union of what any runtime role may ever need, and the Deny
        statements are the lines no grant can cross: IAM beyond passing a ``modelctl-*``
        role (and creating the two SageMaker service-linked roles), network changes, and
        any change to this boundary.
        """
        acct, part = self.account, Aws.PARTITION
        # The physical name is ``{name}-{digest}``, so the pattern ends in a wildcard.
        boundary_arn = f"arn:{part}:iam::{acct}:policy/{self._boundary_name}-*"
        modelctl_roles = self._role_arn(f"{self._prefix}-{self._env}-modelctl-*")
        build_roles = self._build_role_pattern
        slr = self._slr_resources
        # IAM caps a managed policy at 6,144 characters, so the Allow ceilings carry no
        # Sid (each is named in a comment); the Deny lines keep theirs.
        statements = [
            iam.PolicyStatement(
                # S3PlatformBuckets. Every S3 grant in this stack and in the build roles
                # the role manager creates names one of these: the model artifacts bucket,
                # the runtime-data bucket (async I/O under audio-models/, inputs under
                # executions/) and managed derived media (analysis masters under tenant/).
                # The location roles carry their own boundary. No wildcard: nothing here
                # reads a connector or customer bucket, so no other bucket of the account
                # (agents, webhooks, reports, deployable code) is in reach.
                actions=[
                    "s3:GetObject*",
                    "s3:PutObject*",
                    "s3:DeleteObject*",
                    "s3:*MultipartUpload*",
                    "s3:ListBucket*",
                    "s3:GetBucket*",
                ],
                resources=self._boundary_s3_resources(),
            ),
            iam.PolicyStatement(
                # S3BuildSource: the CDK asset the staging and image builds run from, read
                # only (CodeBuild reads its ACL and location too).
                # Reads only ("s3:Get*": objects, ACL, location), for the size limit.
                actions=["s3:Get*"],
                resources=self._build_source_arns(),
            ),
            # The bucket's auto-delete handler locks the bucket before emptying it.
            iam.PolicyStatement(
                # S3ArtifactsBucketTeardown
                actions=["s3:PutBucketPolicy"],
                resources=[f"arn:aws:s3:::{self._prefix}-{self._env}-modelctl-artifacts-*"],
            ),
            iam.PolicyStatement(
                # KmsThroughServices
                actions=[
                    "kms:Decrypt",
                    "kms:Encrypt",
                    "kms:ReEncrypt*",
                    "kms:GenerateDataKey*",
                    "kms:DescribeKey",
                ],
                resources=[self._kms_key.key_arn],
                # secretsmanager: the Hub import token is encrypted with this key.
                conditions=self._via("s3", "sns", "dynamodb", "secretsmanager"),
            ),
            iam.PolicyStatement(
                # Pull for every runtime; push (PutImage plus the layer uploads) only
                # matters to the static image-build role, which also pulls
                # its DLC base images (a foreign repository's own policy refuses a push).
                # EcrModelImages
                actions=[
                    "ecr:BatchGetImage",
                    "ecr:*Layer*",
                    "ecr:Describe*",
                    "ecr:PutImage",
                    "ecr:Get*",
                ],
                resources=[
                    self._repository_arn,
                    *(
                        f"arn:{part}:ecr:*:{dlc}:repository/*"
                        for dlc in ModelRuntime.DLC_REGISTRY_ACCOUNTS
                    ),
                ],
            ),
            # The modelctl-build workflow: its projects, the managed rule
            # .sync uses, and starting the workflow itself.
            iam.PolicyStatement(
                # ModelBuildWorkflow
                actions=[
                    # Start/Stop (and Retry) Build and BatchGet* on modelctl-* projects only
                    "codebuild:*Build",
                    "codebuild:BatchGet*",
                    # only the one Step Functions-managed .sync rule (resources below)
                    "events:*Rule",
                    "events:PutTargets",
                    "states:StartExecution",
                ],
                resources=[
                    self._arn("codebuild", f"project/{self._prefix}-{self._env}-modelctl-*"),
                    self._arn("events", f"rule/{ModelRuntime.SFN_CODEBUILD_SYNC_RULE}"),
                    # modelctl-build and modelctl-preflight (the API starts both).
                    self._arn(
                        "states", "stateMachine:" + ModelRuntime.name("*", self._env, self._prefix)
                    ),
                ],
            ),
            iam.PolicyStatement(
                # Unscoped: every action here supports no resource-level permissions (or
                # is scoped by the role's own policy), so they share one statement; the
                # boundary must stay under IAM's 6,144-character limit.
                # - EcrAuth: ecr:GetAuthorizationToken.
                # - Logs: log groups plus the log-delivery actions Step Functions
                #   execution logging (modelctl-build) needs.
                # - MetricsAndTraces, and the sagemaker-async driver's read-only calls:
                #   alarm state and tags, backlog metrics, the endpoint quota and the
                #   Price List. Without them every cleanup existence probe
                #   failed in testing.
                # - SageMakerListEndpoints (orphan report).
                # - VpcEnis: the VPC-hosting ENI actions.
                # - RuntimeScaling: the worker's own policy limits it to the sagemaker
                #   service namespace.
                actions=[
                    "ecr:GetAuthorizationToken",
                    "logs:CreateLog*",
                    "logs:PutLogEvents",
                    "logs:Describe*",
                    "logs:*LogDeliver*",
                    "logs:PutResourcePolicy",
                    "cloudwatch:PutMetricData",
                    # Application Auto Scaling checks these on "*" for the caller of
                    # RegisterScalableTarget/PutScalingPolicy (AWS documents Resource "*").
                    "cloudwatch:PutMetricAlarm",
                    "cloudwatch:DeleteAlarms",
                    "cloudwatch:Describe*",
                    "cloudwatch:Get*",
                    "cloudwatch:List*",
                    "servicequotas:List*",
                    "pricing:Get*",
                    "xray:Put*",
                    "sagemaker:ListEndpoints",
                    # lambda-container: account reads with no resource scope, and its
                    # functions' log groups (the worker's grant is name-scoped).
                    "lambda:ListFunctions",
                    "lambda:GetAccountSettings",
                    "logs:PutRetentionPolicy",
                    "logs:DeleteLogGroup",
                    "logs:*Tag*",
                    "ec2:CreateNetworkInterface*",
                    "ec2:DeleteNetworkInterface*",
                    "ec2:*PrivateIpAddresses",
                    "ec2:Describe*",
                    "application-autoscaling:*",
                ],
                resources=["*"],
            ),
            iam.PolicyStatement(
                # RuntimeResources: any SageMaker or Lambda action, but only on this
                # deployment's runtime names ({prefix}-{env}-model-*); the worker's own
                # policy narrows it to the driver actions, VPC keys and tag conditions.
                # One SageMaker ARN with a wildcard resource type keeps the boundary under
                # IAM's 6,144-character limit; the namespace is what scopes it.
                actions=["sagemaker:*", "lambda:*"],
                resources=[
                    self._arn("sagemaker", f"*/{self._runtime_prefix}*"),
                    *self._runtime_function_arns,
                ],
            ),
            *(
                [
                    iam.PolicyStatement(
                        # PlatformBusEvents
                        actions=["events:PutEvents"],
                        resources=[self._event_bus_arn],
                    )
                ]
                if self._props.event_bus_name
                else []
            ),
            iam.PolicyStatement(
                # LambdaInvokeControlPlane
                actions=["lambda:InvokeFunction", "lambda:GetFunction"],
                resources=[self._arn("lambda", f"function:{self._prefix}-{self._env}-modelctl-*")],
            ),
            iam.PolicyStatement(
                # SnsAsyncTopics
                actions=["sns:Publish"],
                # Both async topics in one pattern (the boundary is at the size limit).
                resources=[
                    self._arn(
                        "sns",
                        ModelRuntime.name("async-*", self._env, self._prefix),
                    )
                ],
            ),
            iam.PolicyStatement(
                # RuntimeTable, and Config for the location attach (task 7.5; the API's identity
                # policy limits Config to the TENANT#PLATFORM partition). Item, query and batch
                # data actions only (no table or stream admin).
                actions=[
                    "dynamodb:*Item",
                    "dynamodb:Batch*",
                    "dynamodb:Query",
                    "dynamodb:Scan",
                    "dynamodb:DescribeTable",
                ],
                resources=[
                    f"{self._table_arn}*",
                    self._arn(
                        "dynamodb",
                        f"table/{ResourceNames.table_name('config', self._env, self._prefix)}",
                    ),
                ],
            ),
            iam.PolicyStatement(
                # HubImportToken: read by a preflight or gated staging build role, granted
                # per run by exact ARN only.
                # Get: the per-run build role. Put: the API's write-only token route.
                actions=["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"],
                # Created after the boundary, so named here; Secrets Manager adds a suffix.
                resources=[self._arn("secretsmanager", f"secret:{self._hub_secret_name}-*")],
            ),
            iam.PolicyStatement(
                # RuntimeAlarms (tagging stays scoped to this deployment's alarms)
                actions=["cloudwatch:TagResource"],
                resources=self._alarm_arns,
            ),
            iam.PolicyStatement(
                # PassModelctlRoles
                actions=["iam:PassRole"],
                resources=[modelctl_roles],
            ),
            iam.PolicyStatement(
                # SageMakerServiceLinkedRoles. The service-name condition is what limits this
                # to the two SageMaker roles (and the deny below keeps their exact paths), so
                # the resource is the service-linked-role path, written once to fit the boundary.
                actions=["iam:CreateServiceLinkedRole"],
                resources=[self._arn("iam", "role/aws-service-role/*", region=False)],
                conditions={"StringEquals": {"iam:AWSServiceName": list(slr)}},
            ),
            # The role manager's lifecycle of the ephemeral staging roles.
            iam.PolicyStatement(
                # EphemeralBuildRoles
                actions=list(_BUILD_ROLE_ACTIONS),
                resources=[build_roles],
            ),
            # ── Denies ──
            iam.PolicyStatement(
                sid="DenyIamOutsideModelctlRoles",
                effect=iam.Effect.DENY,
                actions=["iam:*"],
                not_resources=[modelctl_roles, *slr.values()],
            ),
            iam.PolicyStatement(
                sid="DenyIamChanges",
                effect=iam.Effect.DENY,
                actions=["iam:Create*", "iam:Delete*", "iam:Put*", "iam:Tag*"],
                # CreateServiceLinkedRole is the one Create* the worker needs; it
                # is limited to the two SageMaker service names by the allow above. The
                # ephemeral build roles are the only roles anything here may create,
                # policy, tag or delete, and only the role manager is granted that.
                not_resources=[*slr.values(), build_roles],
            ),
            iam.PolicyStatement(
                # Never on any resource, build roles and service-linked roles included:
                # no attached policies, trust edits, untagging or instance profiles.
                sid="DenyIamEdits",
                effect=iam.Effect.DENY,
                actions=[
                    "iam:Add*",
                    "iam:Attach*",
                    "iam:Detach*",
                    "iam:Remove*",
                    "iam:Set*",
                    "iam:Untag*",
                    "iam:Update*",
                    "iam:Upload*",
                ],
                resources=["*"],
            ),
            iam.PolicyStatement(
                # No role (build roles included) may change or drop a boundary; the
                # boundary policy itself is covered by the two statements above.
                sid="DenyBoundaryChanges",
                effect=iam.Effect.DENY,
                actions=["iam:*PermissionsBoundary"],
                resources=[boundary_arn, modelctl_roles],
            ),
            iam.PolicyStatement(
                sid="DenyNetworkChanges",
                effect=iam.Effect.DENY,
                actions=[
                    # Mutations only: the Describe* calls VPC hosting needs stay allowed.
                    "ec2:CreateVpc*",
                    "ec2:DeleteVpc*",
                    "ec2:ModifyVpc*",
                    "ec2:AcceptVpc*",
                    "ec2:CreateSubnet*",
                    "ec2:DeleteSubnet*",
                    "ec2:ModifySubnetAttribute",
                    "ec2:CreateRoute*",
                    "ec2:ReplaceRoute*",
                    "ec2:DeleteRoute*",
                    "ec2:AssociateRouteTable",
                    "ec2:DisassociateRouteTable",
                    "ec2:CreateInternetGateway",
                    "ec2:AttachInternetGateway",
                    "ec2:CreateEgressOnlyInternetGateway",
                    "ec2:CreateNatGateway",
                    "ec2:CreateTransitGateway*",
                    "ec2:CreateSecurityGroup",
                    "ec2:DeleteSecurityGroup",
                    "ec2:AuthorizeSecurityGroup*",
                    "ec2:RevokeSecurityGroup*",
                    "ec2:ModifySecurityGroupRules",
                    "ec2:AllocateAddress",
                    "ec2:AssociateAddress",
                    "ec2:ModifyNetworkInterfaceAttribute",
                ],
                resources=["*"],
            ),
        ]
        description = (
            "Permissions boundary for every model-runtime role"
            ": no IAM beyond passing modelctl-* roles, no network changes, no "
            "boundary changes."
        )
        return iam.ManagedPolicy(
            self,
            "RuntimeBoundary",
            managed_policy_name=replacement_safe_policy_name(self._boundary_name, description),
            description=description,
            statements=statements,
        )

    def _create_sagemaker_exec_role(self) -> iam.Role:
        """``modelctl-sagemaker-async-exec`` with today's per-model async reads."""
        role = iam.Role(
            self,
            "SageMakerAsyncExecRole",
            role_name=self._exec_role_name,
            assumed_by=iam.ServicePrincipal("sagemaker.amazonaws.com"),
            permissions_boundary=self._boundary,
            description=(
                "Shared execution role for sagemaker-async runtime models: image pull, "
                "artifact read, async I/O, logs and metrics."
            ),
        )
        # By bucket and prefix, with KMS below carrying kms:ViaService.
        self._grant_runtime_io(role, "SageMakerIo")
        role.add_to_policy(
            iam.PolicyStatement(
                sid="KmsThroughS3AndSns",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("s3", "sns"),
            )
        )
        self._repository.grant_pull(role)
        role.add_to_policy(
            iam.PolicyStatement(
                sid="EndpointLogsAndMetrics",
                actions=[
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:DescribeLogStreams",
                    "cloudwatch:PutMetricData",
                ],
                resources=["*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="PublishAsyncTopics", actions=["sns:Publish"], resources=self._topic_arns
            )
        )
        # VPC hosting (SageMaker "Give SageMaker access to resources in your VPC"),
        # retained as the fallback when the inference service-linked role is absent.
        role.add_to_policy(
            iam.PolicyStatement(
                sid="VpcHostingEnis",
                actions=[
                    "ec2:CreateNetworkInterface",
                    "ec2:CreateNetworkInterfacePermission",
                    "ec2:DeleteNetworkInterface",
                    "ec2:DeleteNetworkInterfacePermission",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeVpcs",
                    "ec2:DescribeVpcEndpoints",
                    "ec2:DescribeDhcpOptions",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                ],
                resources=["*"],
            )
        )
        return role

    def _create_lambda_exec_role(self) -> iam.Role:
        """``modelctl-lambda-container-exec``: what a runtime model function may do.

        Image pull is not here: Lambda pulls through its service principal, which the
        repository policy allows for ``{prefix}-{env}-model-*`` functions only. The
        function reads its bundle and inputs from account S3 through the restricted
        gateway endpoint, writes to its own log group, and holds the VPC ENI actions every
        VPC function's role needs (AWSLambdaVPCAccessExecutionRole).
        """
        role = iam.Role(
            self,
            "LambdaContainerExecRole",
            role_name=self._lambda_exec_role_name,
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            permissions_boundary=self._boundary,
            description=(
                "Shared execution role for lambda-container runtime models: bundle and input "
                "reads, async I/O, logs, metrics and VPC ENIs."
            ),
        )
        # The same data contract as the SageMaker role: one shared role per runtime.
        self._grant_runtime_io(role, "LambdaIo")
        role.add_to_policy(
            iam.PolicyStatement(
                sid="KmsThroughS3",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("s3"),
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="OwnLogGroups",
                actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                resources=self._runtime_log_group_arns,
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="RuntimeMetrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                # Lambda's VPC attachment (AWSLambdaVPCAccessExecutionRole): EC2 supports no
                # resource-level scope for these on the function's behalf.
                sid="VpcFunctionEnis",
                actions=[
                    "ec2:CreateNetworkInterface",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeSubnets",
                    "ec2:DeleteNetworkInterface",
                    "ec2:AssignPrivateIpAddresses",
                    "ec2:UnassignPrivateIpAddresses",
                ],
                resources=["*"],
            )
        )
        return role

    def _create_restricted_s3_endpoint(self) -> ec2.CfnVPCEndpoint:
        """A dedicated S3 gateway endpoint on the model route tables only.

        CoreStack's general S3 endpoint excludes these route tables, so this policy is
        the only S3 path an isolated model container has: three buckets, five actions.
        """
        resources = [
            *self._bucket_arns(self._artifacts_bucket.bucket_name),
            *self._bucket_arns(self._pipeline_bucket_name),
            *self._bucket_arns(self._derived_bucket_name),
        ]
        return ec2.CfnVPCEndpoint(
            self,
            "ModelS3GatewayEndpoint",
            vpc_id=ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.core_vpc_id(self._prefix, self._env)
            ),
            service_name=f"com.amazonaws.{self.region}.s3",
            vpc_endpoint_type="Gateway",
            route_table_ids=list(self._network["route_table_ids"]),
            policy_document={
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "ModelRuntimeBucketsOnly",
                        "Effect": "Allow",
                        "Principal": "*",
                        "Action": [
                            "s3:GetObject",
                            "s3:ListBucket",
                            "s3:PutObject",
                            "s3:AbortMultipartUpload",
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": resources,
                    }
                ],
            },
        )

    # ------------------------------------------------------------------
    # Lambdas
    # ------------------------------------------------------------------

    def _lookup_models_runtime_layer(self) -> lambda_.ILayerVersion:
        """The ``models-runtime`` layer ARN LayerBuildStack publishes (task 1.1b).

        The variant matches the factory defaults (``LambdaConstants.PYTHON_VERSION``,
        arm64), the one ``ServiceDepsLayersConstruct`` seeds and triggers.
        """
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "ModelsRuntimeLayer",
            ssm.StringParameter.value_for_string_parameter(
                self,
                LambdaLayers.SSMPaths.layer_arn(
                    resource_prefix=self._prefix,
                    layer_name=MODELS_RUNTIME_LAYER,
                    python_version=LambdaConstants.PYTHON_VERSION,
                    architecture="arm64",
                    environment=self._env,
                ),
            ),
        )

    def _create_deploy_model_worker(self) -> PythonLambdaConstruct:
        prefix, env = self._prefix, self._env
        net = self._network
        experimental = (
            ()
            if env in ModelRuntime.PRODUCTION_ENVIRONMENTS
            else tuple(self._props.experimental_drivers)
        )
        worker = self._factory.worker_function(
            "DeployModelFn",
            # The dispatcher imports the table adapter, the driver registry and the drivers
            # relatively, so the asset is the ``runtime`` package (as for modelctl-api).
            entry=self._runtime_asset,
            handler=ModelRuntime.DEPLOY_MODEL_HANDLER,
            layers_extra=[self._models_runtime_layer],
            function_name=ModelRuntime.function_name(ModelRuntime.DEPLOY_MODEL_FUNCTION),
            description="Model runtime deploy worker and reconcile job",
            profile=LambdaProfiles.BACKGROUND,
            environment_variables={
                ModelRuntime.EXPERIMENTAL_DRIVERS_ENV: ",".join(experimental),
                "MODELS_RUNTIME_TABLE_NAME": self._table_name,
                "MODELCTL_ARTIFACTS_BUCKET": self._artifacts_bucket.bucket_name,
                "MODELCTL_IMAGES_REPOSITORY": self._repository_name,
                "MODELCTL_EXEC_ROLE_ARN": self._exec_role.role_arn,
                "MODELCTL_LAMBDA_EXEC_ROLE_ARN": self._lambda_exec_role.role_arn,
                "MODELCTL_LAMBDA_LOG_RETENTION_DAYS": str(self._log_retention_days),
                "MODEL_SUBNET_IDS": Fn.join(",", list(net["subnet_ids"])),
                "MODEL_SECURITY_GROUP_ID": net["security_group_id"],
                "MODELCTL_ASYNC_SUCCESS_TOPIC_ARN": self._success_topic.topic_arn,
                "MODELCTL_ASYNC_FAILURE_TOPIC_ARN": self._failure_topic.topic_arn,
                # Async I/O lives in the pipeline data bucket under the existing
                # audio-models/<id>/async-* contract; outputs are KMS-encrypted
                # with the core key (AsyncInferenceConfig.OutputConfig.KmsKeyId).
                "MODELCTL_IO_BUCKET": self._pipeline_bucket_name,
                "MODELCTL_KMS_KEY_ARN": self._kms_key.key_arn,
                "RESOURCE_PREFIX": prefix,
                "ENVIRONMENT": env,
            },
        )
        for statement in self._deploy_model_statements():
            worker.add_to_role_policy(statement)
        # The worker follows up a provisioning Lambda Deployment by sending itself an
        # ``observe`` command (Lambda has no state-change event). The ARN is built from the
        # fixed name: referencing ``worker.function`` here would make the function depend on
        # a policy that depends on the function.
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="FollowUpSelfInvoke",
                actions=["lambda:InvokeFunction"],
                resources=[
                    Stack.of(self).format_arn(
                        service="lambda",
                        resource="function",
                        resource_name=f"{prefix}-{env}-"
                        + ModelRuntime.function_name(ModelRuntime.DEPLOY_MODEL_FUNCTION),
                        arn_format=ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )
        # The lambda-container driver's grants live in their own managed policy: with the
        # SageMaker ones they exceed IAM's 10,240-character inline limit for one role.
        iam.ManagedPolicy(
            self,
            "LambdaContainerWorkerPolicy",
            # No fixed name: a description edit replaces the policy (see policy_names).
            description="deploy_model's lambda-container driver grants",
            statements=self._lambda_container_statements(),
            roles=[worker.function.role],  # type: ignore[list-item]
        )
        # The sagemaker-async driver tells a stalled create (no instance launched) from a
        # slow one by whether the endpoint's log group has a stream. Own managed policy, no
        # fixed name (see policy_names): the inline policy is near IAM's size limit.
        iam.ManagedPolicy(
            self,
            "EndpointLaunchProbePolicy",
            description="deploy_model: read the log streams of its own SageMaker endpoints",
            statements=[
                iam.PolicyStatement(
                    sid="EndpointLaunchProbe",
                    actions=["logs:DescribeLogStreams"],
                    resources=self._endpoint_log_group_arns(),
                )
            ],
            roles=[worker.function.role],  # type: ignore[list-item]
        )
        if self._props.event_bus_name:
            # Audit events go through the existing audit indexer path: the
            # platform bus, source media-lake.models, tenant PLATFORM.
            worker.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AuditEventsToPlatformBus",
                    actions=["events:PutEvents"],
                    resources=[self._event_bus_arn],
                )
            )
        self._table.grant_read_write_data(worker.function)
        self._artifacts_bucket.grant_read(worker.function)
        return worker

    def _create_alarms(self) -> list[cloudwatch.Alarm]:
        """Alarms on the reconcile gauges, to the platform alarm topic.

        ``rollback_failed`` needs manual recovery, ``cleanup_pending`` may still be
        billing, and ``RESOURCE_MISSING`` means a ready Deployment lost its resource.
        Missing data is not breaching: the gauges are published every reconcile run.
        """
        prefix, env = self._prefix, self._env
        topic = import_alarm_topic(
            self, "PlatformAlarmTopic", resource_prefix=prefix, environment=env
        )
        alarms = []
        for short, metric_name in ModelRuntime.ALARMS.items():
            alarm = cloudwatch.Alarm(
                self,
                f"Alarm{''.join(p.capitalize() for p in short.split('-'))}",
                alarm_name=ModelRuntime.name(short, env, prefix),
                alarm_description=f"Runtime models: {metric_name} >= 1 (design §9.5, §16)",
                metric=cloudwatch.Metric(
                    namespace=ModelRuntime.METRICS_NAMESPACE,
                    metric_name=metric_name,
                    dimensions_map={"service": ModelRuntime.METRICS_SERVICE},
                    statistic="Maximum",
                    period=Duration.minutes(ModelRuntime.RECONCILE_RATE_MINUTES),
                ),
                threshold=1,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(topic))
            alarms.append(alarm)
        # Reconcile liveness: missing data is breaching here, so a stopped schedule or a
        # crashing run alarms instead of going quiet.
        liveness = cloudwatch.Alarm(
            self,
            "AlarmReconcileLiveness",
            alarm_name=ModelRuntime.name(ModelRuntime.LIVENESS_ALARM, env, prefix),
            alarm_description=(
                "Runtime models: reconcile published no run for "
                f"{2 * ModelRuntime.RECONCILE_RATE_MINUTES} minutes"
            ),
            metric=cloudwatch.Metric(
                namespace=ModelRuntime.METRICS_NAMESPACE,
                metric_name=ModelRuntime.METRIC_RECONCILE_RUNS,
                dimensions_map={"service": ModelRuntime.METRICS_SERVICE},
                statistic="Sum",
                period=Duration.minutes(ModelRuntime.RECONCILE_RATE_MINUTES),
            ),
            threshold=1,
            evaluation_periods=2,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
        )
        liveness.add_alarm_action(cloudwatch_actions.SnsAction(topic))
        alarms.append(liveness)
        return alarms

    @property
    def _alarm_arns(self) -> list[str]:
        """This deployment's runtime alarms, and the target-tracking alarms Application
        Auto Scaling creates for its endpoints (``TargetTracking-endpoint/<name>/…``)."""
        return [
            self._arn("cloudwatch", f"alarm:{self._runtime_prefix}*"),
            self._arn("cloudwatch", f"alarm:TargetTracking-endpoint/{self._runtime_prefix}*"),
        ]

    def _deploy_model_statements(self) -> list[iam.PolicyStatement]:
        """The worker's IAM, statement by statement (SageMaker driver)."""
        deployment = f"{self._prefix}-{self._env}"
        request_tags = {
            f"aws:RequestTag/{ModelRuntime.TAG_DEPLOYMENT}": deployment,
            f"aws:RequestTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
        }
        tag_keys = {"aws:TagKeys": list(ModelRuntime.ALLOWED_TAG_KEYS)}
        resource_tags = {
            f"aws:ResourceTag/{ModelRuntime.TAG_DEPLOYMENT}": deployment,
            f"aws:ResourceTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
        }
        net = self._network
        slr = self._slr_resources
        return [
            # CreateModel alone carries the VPC keys, so it is its own statement: the
            # model must be placed in exactly the isolated subnets and security group
            # and Null=false refuses a model with no VpcConfig at all.
            iam.PolicyStatement(
                sid="SageMakerCreateModelInModelVpc",
                actions=["sagemaker:CreateModel"],
                resources=self._sagemaker_arns("model"),
                conditions={
                    "StringEquals": request_tags,
                    "ForAllValues:StringEquals": {
                        **tag_keys,
                        "sagemaker:VpcSubnets": list(net["subnet_ids"]),
                        "sagemaker:VpcSecurityGroupIds": [net["security_group_id"]],
                    },
                    "Null": {
                        "sagemaker:VpcSubnets": "false",
                        "sagemaker:VpcSecurityGroupIds": "false",
                    },
                },
            ),
            iam.PolicyStatement(
                sid="SageMakerCreateEndpoints",
                actions=["sagemaker:CreateEndpointConfig", "sagemaker:CreateEndpoint"],
                resources=self._sagemaker_arns("endpoint-config", "endpoint"),
                conditions={"StringEquals": request_tags, "ForAllValues:StringEquals": tag_keys},
            ),
            iam.PolicyStatement(
                sid="SageMakerTagOnCreate",
                actions=["sagemaker:AddTags"],
                resources=self._sagemaker_arns("model", "endpoint-config", "endpoint"),
                conditions={"StringEquals": request_tags, "ForAllValues:StringEquals": tag_keys},
            ),
            iam.PolicyStatement(
                sid="SageMakerUpdateDeleteOwned",
                actions=[
                    "sagemaker:UpdateEndpoint",
                    "sagemaker:DeleteModel",
                    "sagemaker:DeleteEndpointConfig",
                    "sagemaker:DeleteEndpoint",
                ],
                resources=self._sagemaker_arns("model", "endpoint-config", "endpoint"),
                conditions={"StringEquals": resource_tags},
            ),
            iam.PolicyStatement(
                sid="SageMakerDescribe",
                actions=[
                    "sagemaker:DescribeModel",
                    "sagemaker:DescribeEndpointConfig",
                    "sagemaker:DescribeEndpoint",
                ],
                resources=self._sagemaker_arns("model", "endpoint-config", "endpoint"),
            ),
            iam.PolicyStatement(
                sid="EndpointAutoScaling",
                actions=[
                    "application-autoscaling:RegisterScalableTarget",
                    "application-autoscaling:DeregisterScalableTarget",
                    "application-autoscaling:PutScalingPolicy",
                    "application-autoscaling:DeleteScalingPolicy",
                    "application-autoscaling:TagResource",
                ],
                resources=[self._arn("application-autoscaling", "scalable-target/*")],
                conditions={
                    "StringEquals": {"application-autoscaling:service-namespace": "sagemaker"}
                },
            ),
            iam.PolicyStatement(
                sid="EndpointAutoScalingDescribe",
                actions=["application-autoscaling:Describe*"],
                resources=["*"],
            ),
            # Read-only calls the driver makes: the ownership check before reusing or
            # deleting a resource (ListTags), alarm state and backlog metrics, the
            # instance-type endpoint quota and the Price List. None of these
            # supports resource-level scoping except the SageMaker tag read.
            iam.PolicyStatement(
                sid="SageMakerListTags",
                actions=["sagemaker:ListTags"],
                resources=self._sagemaker_arns("model", "endpoint-config", "endpoint"),
            ),
            iam.PolicyStatement(
                sid="RuntimeAlarmsRead",
                actions=[
                    "cloudwatch:DescribeAlarms",
                    "cloudwatch:ListTagsForResource",
                    "cloudwatch:GetMetricStatistics",
                ],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="QuotaAndPriceRead",
                actions=["servicequotas:ListServiceQuotas", "pricing:GetProducts"],
                resources=["*"],
            ),
            # Pool headroom at create time: how many instances of each type the account's
            # live endpoints hold (any endpoint counts against the quota, not only ours).
            iam.PolicyStatement(
                sid="EndpointUsageRead",
                actions=["sagemaker:DescribeEndpoint", "sagemaker:DescribeEndpointConfig"],
                resources=[
                    self._arn("sagemaker", "endpoint/*"),
                    self._arn("sagemaker", "endpoint-config/*"),
                ],
            ),
            iam.PolicyStatement(
                sid="RuntimeAlarms",
                actions=["cloudwatch:TagResource"],
                resources=self._alarm_arns,
            ),
            # Application Auto Scaling checks that the caller of RegisterScalableTarget /
            # PutScalingPolicy may do what it will then do for it: change the variant's
            # capacity and manage the target-tracking alarms it names
            # "TargetTracking-endpoint/<endpoint>/…" (AWS: "Permissions required for API
            # actions on target services and CloudWatch", SageMaker endpoints). Missing,
            # RegisterScalableTarget failed live in testing.
            iam.PolicyStatement(
                sid="EndpointScalingOnBehalf",
                actions=["sagemaker:UpdateEndpointWeightsAndCapacities"],
                resources=self._sagemaker_arns("endpoint"),
            ),
            # Application Auto Scaling evaluates the caller's alarm permissions without a
            # resource, so a grant scoped to alarm ARNs is refused (IAM simulation and
            # the live error agree); AWS's documented policy uses Resource "*".
            iam.PolicyStatement(
                sid="ScalingAlarmsOnBehalf",
                actions=["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms"],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="PassSageMakerExecRole",
                actions=["iam:PassRole"],
                resources=[self._exec_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ),
            *[
                iam.PolicyStatement(
                    sid=sid,
                    actions=["iam:CreateServiceLinkedRole"],
                    resources=[slr[service]],
                    conditions={"StringEquals": {"iam:AWSServiceName": service}},
                )
                for sid, service in (
                    ("SageMakerInferenceSlr", ModelRuntime.SAGEMAKER_INFERENCE_SERVICE),
                    ("SageMakerAutoScalingSlr", ModelRuntime.SAGEMAKER_AUTOSCALING_SERVICE),
                )
            ],
            iam.PolicyStatement(
                sid="ModelVpcDescribe",
                actions=[
                    "ec2:DescribeVpcs",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                    "ec2:DescribeVpcEndpoints",
                ],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="ImageDescribe",
                actions=[
                    "ecr:DescribeImages",
                    "ecr:DescribeRepositories",
                    "ecr:BatchGetImage",
                ],
                resources=[self._repository_arn],
            ),
            # The reconcile orphan report lists {prefix}-{env}-model-* endpoints.
            # ListEndpoints supports no resource-level scoping; it is read-only.
            iam.PolicyStatement(
                sid="SageMakerListEndpoints",
                actions=["sagemaker:ListEndpoints"],
                resources=["*"],
            ),
            # The reconcile gauges, only in the runtime-model namespace.
            iam.PolicyStatement(
                sid="RuntimeMetrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {"cloudwatch:namespace": ModelRuntime.METRICS_NAMESPACE}
                },
            ),
        ]

    def _lambda_container_statements(self) -> list[iam.PolicyStatement]:
        """The worker's IAM for the ``lambda-container`` driver.

        Create and configuration updates carry the VPC condition keys: a function must be
        placed in exactly the isolated model subnets and security group, and ``Null=false``
        refuses one with no ``VpcConfig`` at all. Everything that changes an existing
        function requires this deployment's ownership tags on it.
        """
        deployment = f"{self._prefix}-{self._env}"
        request_tags = {
            f"aws:RequestTag/{ModelRuntime.TAG_DEPLOYMENT}": deployment,
            f"aws:RequestTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
        }
        tag_keys = {"aws:TagKeys": list(ModelRuntime.ALLOWED_TAG_KEYS)}
        resource_tags = {
            f"aws:ResourceTag/{ModelRuntime.TAG_DEPLOYMENT}": deployment,
            f"aws:ResourceTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
        }
        net = self._network
        vpc: dict[str, dict[str, Any]] = {
            "ForAllValues:StringEquals": {
                "lambda:SubnetIds": list(net["subnet_ids"]),
                "lambda:SecurityGroupIds": [net["security_group_id"]],
            },
            "Null": {"lambda:SubnetIds": "false", "lambda:SecurityGroupIds": "false"},
        }
        functions = self._runtime_function_arns
        return [
            iam.PolicyStatement(
                sid="LambdaCreateFunctionInModelVpc",
                actions=["lambda:CreateFunction"],
                resources=functions,
                conditions={
                    "StringEquals": request_tags,
                    **vpc,
                    "ForAllValues:StringEquals": {
                        **vpc["ForAllValues:StringEquals"],
                        **tag_keys,
                    },
                },
            ),
            iam.PolicyStatement(
                sid="LambdaTagOnCreate",
                actions=["lambda:TagResource"],
                resources=functions,
                conditions={"StringEquals": request_tags, "ForAllValues:StringEquals": tag_keys},
            ),
            iam.PolicyStatement(
                sid="LambdaUpdateConfigurationInModelVpc",
                actions=["lambda:UpdateFunctionConfiguration"],
                resources=functions,
                conditions={"StringEquals": resource_tags, **vpc},
            ),
            iam.PolicyStatement(
                sid="LambdaChangeOwned",
                actions=[
                    "lambda:UpdateFunctionCode",
                    "lambda:PublishVersion",
                    "lambda:CreateAlias",
                    "lambda:UpdateAlias",
                    "lambda:PutFunctionConcurrency",
                    "lambda:DeleteFunction",
                ],
                resources=functions,
                conditions={"StringEquals": resource_tags},
            ),
            iam.PolicyStatement(
                sid="LambdaReadRuntimeFunctions",
                actions=[
                    "lambda:GetFunction",
                    "lambda:GetFunctionConfiguration",
                    "lambda:GetAlias",
                    "lambda:ListVersionsByFunction",
                    "lambda:GetFunctionConcurrency",
                ],
                resources=functions,
            ),
            # Neither supports resource-level permissions; both are read-only.
            iam.PolicyStatement(
                sid="LambdaListAndAccountSettings",
                actions=["lambda:ListFunctions", "lambda:GetAccountSettings"],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="PassLambdaContainerExecRole",
                actions=["iam:PassRole"],
                resources=[self._lambda_exec_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}},
            ),
            # Lambda checks the caller can read the image it is given (same-account ECR).
            iam.PolicyStatement(
                sid="LambdaImageRead",
                actions=["ecr:GetDownloadUrlForLayer", "ecr:GetRepositoryPolicy"],
                resources=[self._repository_arn],
            ),
            iam.PolicyStatement(
                sid="RuntimeLogGroupCreate",
                actions=["logs:CreateLogGroup", "logs:TagResource", "logs:TagLogGroup"],
                resources=self._runtime_log_group_arns,
                conditions={"StringEquals": request_tags, "ForAllValues:StringEquals": tag_keys},
            ),
            iam.PolicyStatement(
                sid="RuntimeLogGroupManage",
                actions=[
                    "logs:PutRetentionPolicy",
                    "logs:DeleteLogGroup",
                    "logs:ListTagsForResource",
                    "logs:ListTagsLogGroup",
                ],
                resources=self._runtime_log_group_arns,
            ),
            iam.PolicyStatement(
                sid="RuntimeLogGroupDescribe",
                actions=["logs:DescribeLogGroups"],
                resources=["*"],
            ),
        ]

    def _create_home_location(self) -> CustomResource:
        """The idempotent ``LOCATION#home`` writer."""
        env, net = self._env, self._network
        writer = self._factory.public_function(
            "HomeLocationWriterFn",
            entry=repo_path(*HOME_LOCATION_ENTRY),
            function_name=ModelRuntime.function_name(ModelRuntime.HOME_LOCATION_FUNCTION),
            description="Writes the models-runtime LOCATION#home record",
            profile=LambdaProfiles.LIGHT,
        )
        writer.add_to_role_policy(
            iam.PolicyStatement(
                sid="HomeLocationItem",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                ],
                resources=[self._table_arn],
            )
        )
        writer.add_to_role_policy(
            iam.PolicyStatement(
                sid="TableKeyThroughDynamoDb",
                actions=["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("dynamodb"),
            )
        )
        provider = CustomResourceProvider(
            self,
            "HomeLocationProvider",
            props=CustomResourceProviderProps(
                handler=writer.function, removal_policy=RemovalPolicy.DESTROY
            ),
        )
        resource = CustomResource(
            self,
            "HomeLocation",
            service_token=provider.service_token,
            resource_type="Custom::ModelRuntimeHomeLocation",
            # Every stack-owned fact is a property, so any change re-runs the handler
            # (CloudFormation sends Update only when a property changes).
            properties={
                "TableName": self._table.table_name,
                "Partition": Aws.PARTITION,
                "AccountId": self.account,
                "Region": self.region,
                "NetworkProfile": {
                    "subnetIds": list(net["subnet_ids"]),
                    "securityGroupId": net["security_group_id"],
                    "routeTableIds": list(net["route_table_ids"]),
                },
                "ArtifactBucket": self._artifacts_bucket.bucket_name,
                "ImageRepository": self._repository.repository_name,
                "KmsKeyArn": self._kms_key.key_arn,
                "EnabledDrivers": home_enabled_drivers(env, self._props.experimental_drivers),
                "DriverVersionRange": ModelRuntime.HOME_DRIVER_VERSION_RANGE,
                "ResidencyJurisdictions": list(self._props.residency_jurisdictions),
                "ResidencyTags": list(self._props.residency_tags),
            },
        )
        # The record names the table; write it only once the table and its key grant exist.
        resource.node.add_dependency(self._table_construct)
        return resource

    # ------------------------------------------------------------------
    # The model-build workflow
    # ------------------------------------------------------------------

    def _build_name(self, short: str) -> str:
        return ModelRuntime.name(short, self._env, self._prefix)

    def _project_arn(self, name: str) -> str:
        return self._arn("codebuild", f"project/{name}")

    def _build_log_group(self, construct_id: str, project_name: str) -> logs.LogGroup:
        return logs.LogGroup(
            self,
            construct_id,
            log_group_name=f"/aws/codebuild/{project_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )

    def _create_build_workflow(self) -> None:
        """Projects, roles, the three build Lambdas and ``modelctl-build``."""
        # The SOURCE of both kinds of build: only the image and package trees, the
        # staging script, the image registry and the two buildspecs. The per-run staging
        # role is granted exactly this one object.
        self._build_source_asset()
        self._image_role = self._create_image_build_role()
        self._image_projects = {
            arch: self._create_image_project(arch) for arch in ModelRuntime.IMAGE_ARCHITECTURES
        }
        self._staging_project_name = self._build_name(ModelRuntime.STAGING_PROJECT)
        self._staging_log_group = self._build_log_group(
            "StagingLogGroup", self._staging_project_name
        )
        self._staging_static_role = self._create_staging_static_role()
        self._staging_project = self._create_staging_project()
        self._replicator_project = self._create_replicator()
        self._build_role_manager = self._create_build_role_manager()
        self._build_resolver = self._create_build_resolver()
        self._build_finalizer = self._create_build_finalizer()
        self._build_state_machine = self._create_build_state_machine()
        self._preflight_finalizer = self._create_preflight_finalizer()
        self._preflight_state_machine = self._create_preflight_state_machine()

    def _create_image_build_role(self) -> iam.Role:
        """The static image-build role: source, logs, ECR auth and push, its own results.

        No model-artifact read and no Hub secret. The CodeBuild L2 adds the
        source-asset read and each project's log-group write when the role is attached.
        """
        role = iam.Role(
            self,
            "ImageBuildRole",
            role_name=self._build_name(ModelRuntime.IMAGE_BUILD_ROLE),
            assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"),
            permissions_boundary=self._boundary,
            description="Static service role of the modelctl image-build projects",
        )
        self._repository.grant_pull_push(role)
        role.add_to_policy(
            iam.PolicyStatement(
                sid="DescribeModelImages",
                actions=["ecr:DescribeImages"],
                resources=[self._repository_arn],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="PullDlcBaseImages",
                actions=["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                resources=[
                    f"arn:{Aws.PARTITION}:ecr:*:{dlc}:repository/*"
                    for dlc in ModelRuntime.DLC_REGISTRY_ACCOUNTS
                ],
            )
        )
        # Write-only, and only the image result objects of a run (never models/*).
        results = self._artifacts_bucket.arn_for_objects(
            f"{ModelRuntime.STAGING_PREFIX}*/image-*.json"
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteImageResults", actions=["s3:PutObject"], resources=[results]
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ImageResultsKeyThroughS3",
                actions=["kms:GenerateDataKey"],
                resources=[self._kms_key.key_arn],
                conditions={
                    **self._via("s3"),
                    "StringLike": {"kms:EncryptionContext:aws:s3:arn": results},
                },
            )
        )
        return role

    def _create_image_project(self, arch: str) -> codebuild.Project:
        name = self._build_name(f"{ModelRuntime.IMAGE_BUILD_PROJECT}-{arch}")
        log_group = self._build_log_group(f"ImageBuildLogGroup{arch.capitalize()}", name)
        build_image = (
            codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5
            if arch == "amd64"
            else codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0
        )
        return codebuild.Project(
            self,
            f"ImageBuild{arch.capitalize()}",
            project_name=name,
            role=self._image_role,
            description=(
                f"Builds ONE model serving image ({arch}) into modelctl-images under its "
                "content-addressed tag (step 2)"
            ),
            environment=codebuild.BuildEnvironment(
                build_image=build_image,
                compute_type=codebuild.ComputeType.LARGE,
                privileged=True,
            ),
            build_spec=codebuild.BuildSpec.from_source_filename(ModelRuntime.IMAGE_BUILDSPEC),
            source=codebuild.Source.s3(
                bucket=self._build_source.bucket, path=self._build_source.s3_object_key
            ),
            environment_variables={
                "ECR_REPO_URI": codebuild.BuildEnvironmentVariable(
                    value=self._repository.repository_uri
                ),
                "ECR_REPO_NAME": codebuild.BuildEnvironmentVariable(value=self._repository_name),
                "ARTIFACTS_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._artifacts_bucket.bucket_name
                ),
                "TARGET_PLATFORM": codebuild.BuildEnvironmentVariable(value=f"linux/{arch}"),
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            timeout=Duration.minutes(ModelRuntime.IMAGE_BUILD_TIMEOUT_MINUTES),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(enabled=True, log_group=log_group)
            ),
        )

    def _create_staging_static_role(self) -> iam.Role:
        """The staging project's own role: a placeholder CodeBuild requires, logs only.

        Every build runs with ``serviceRoleOverride`` = the run's ephemeral role,
        so this role is never what writes a model artifact or reads the Hub secret. It is
        attached immutable, so the CodeBuild L2 cannot widen it with source or report
        grants.
        """
        role = iam.Role(
            self,
            "StagingStaticRole",
            role_name=self._build_name(ModelRuntime.STAGING_STATIC_ROLE),
            assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"),
            permissions_boundary=self._boundary,
            description=(
                "Placeholder service role of the modelctl staging project: logs only; every "
                "build overrides it with a per-run role"
            ),
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="StagingLogStreamsOnly",
                actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[f"{self._staging_log_group.log_group_arn}:log-stream:*"],
            )
        )
        return role

    def _create_replicator(self) -> codebuild.Project:
        """The replicator project and its static role.

        It reads home images and bundle objects, writes the run's result, and may write to a
        location only where that location's foundation grants this exact role: bundle objects
        under ``models/`` in its artifact bucket, and image pushes through a
        ``replicate-image`` session on its model location role.
        """
        name = self._build_name(ModelRuntime.REPLICATOR_PROJECT)
        log_group = self._build_log_group("ReplicatorLogGroup", name)
        part, location = Aws.PARTITION, f"{self._prefix}-{self._env}-modelctl"
        # Its own ceiling: the stack boundary keeps S3 and KMS to this account, and this role
        # alone writes into location accounts. It may do exactly what it is granted, no IAM.
        scope = Construct(self, "Replicator")
        replicator_s3 = [
            "s3:GetObject*",
            "s3:PutObject",
            "s3:*MultipartUpload*",
            "s3:ListBucket",
            "s3:GetBucketLocation",
            "s3:GetBucketAcl",
        ]
        boundary = iam.ManagedPolicy(
            scope,
            "Boundary",
            # No fixed name: a description edit replaces the policy (see policy_names).
            description="Ceiling of the modelctl replicator",
            statements=[
                # Location artifact buckets live in other accounts and are named at run
                # time: any bucket that is not this deployment's own.
                outside_platform_buckets(
                    replicator_s3,
                    resource_prefix=self._prefix,
                    environment=self._env,
                    account_id=self.account,
                ),
                # In this deployment: the home bundles and replica results in the model
                # artifacts bucket, and the build-source asset it runs from.
                iam.PolicyStatement(
                    actions=replicator_s3,
                    resources=[
                        PlatformBuckets.bucket_pattern(
                            "modelctl-artifacts", self._prefix, self._env, self.account
                        ),
                        *self._build_source_arns(),
                    ],
                ),
                iam.PolicyStatement(
                    actions=[
                        "kms:Decrypt",
                        "kms:GenerateDataKey",
                        "sts:AssumeRole",
                        "sts:TagSession",
                        "sts:SetSourceIdentity",
                        "ecr:GetAuthorizationToken",
                        "ecr:BatchGetImage",
                        "ecr:GetDownloadUrlForLayer",
                        "ecr:BatchCheckLayerAvailability",
                        "ecr:DescribeImages",
                        "logs:CreateLogGroup",
                        "logs:CreateLogStream",
                        "logs:PutLogEvents",
                        "codebuild:CreateReport*",
                        "codebuild:UpdateReport",
                        "codebuild:BatchPutTestCases",
                        "codebuild:BatchPutCodeCoverages",
                    ],
                    resources=["*"],
                ),
                iam.PolicyStatement(
                    sid="DenyIam", effect=iam.Effect.DENY, actions=["iam:*"], resources=["*"]
                ),
            ],
        )
        # A narrower scope's boundary wins over the stack's (CDK applies the nearest).
        iam.PermissionsBoundary.of(scope).apply(boundary)
        role = iam.Role(
            scope,
            "Role",
            role_name=self._build_name(ModelRuntime.REPLICATOR_ROLE),
            assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"),
            description="Replicates ArtifactSets into model locations",
        )
        self._repository.grant_pull(role)
        bucket = self._artifacts_bucket.bucket_arn
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadHomeBundles",
                actions=[
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:GetObjectAttributes",
                    "s3:GetObjectVersionAttributes",
                ],
                resources=[f"{bucket}/models/*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteResults",
                actions=["s3:PutObject"],
                resources=[f"{bucket}/models-staging/replicas/*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="HomeKeyThroughS3",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("s3"),
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="PushThroughLocationRoles",
                actions=["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
                resources=[f"arn:{part}:iam::*:role/{location}-*-location"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteLocationBundles",
                actions=[
                    # GetObjectAttributes (the landed-object check) is authorized as GetObject.
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:PutObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                    "s3:GetObjectAttributes",
                    "s3:ListBucket",
                ],
                resources=[
                    f"arn:{Aws.PARTITION}:s3:::{location}-artifacts-*",
                    f"arn:{Aws.PARTITION}:s3:::{location}-artifacts-*/models/*",
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="LocationKeysThroughS3",
                actions=["kms:GenerateDataKey", "kms:Decrypt"],
                resources=[f"arn:{Aws.PARTITION}:kms:*:*:key/*"],
                conditions={
                    "StringLike": {
                        "kms:ViaService": "s3.*.amazonaws.com",
                        "kms:EncryptionContext:aws:s3:arn": (
                            f"arn:{Aws.PARTITION}:s3:::{location}-artifacts-*/models/*"
                        ),
                    }
                },
            )
        )
        return codebuild.Project(
            self,
            "ReplicatorProject",
            project_name=name,
            role=role,
            description="Copies one ArtifactSet into one model location",
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
                compute_type=codebuild.ComputeType.LARGE,
            ),
            build_spec=codebuild.BuildSpec.from_source_filename(ModelRuntime.REPLICATOR_BUILDSPEC),
            source=codebuild.Source.s3(
                bucket=self._build_source.bucket, path=self._build_source.s3_object_key
            ),
            environment_variables=CodeBuild.aws_cli_retry_env_vars(),
            timeout=Duration.minutes(ModelRuntime.REPLICATOR_TIMEOUT_MINUTES),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(enabled=True, log_group=log_group)
            ),
        )

    def _create_staging_project(self) -> codebuild.Project:
        return codebuild.Project(
            self,
            "StagingProject",
            project_name=self._staging_project_name,
            role=self._staging_static_role.without_policy_updates(),
            description=(
                "Stages ONE model bundle, content-addressed, as the run's ephemeral role "
                "(serviceRoleOverride)"
            ),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
                # Fetch, hash and upload: files up to 5 GB are spooled to local disk.
                compute_type=codebuild.ComputeType.LARGE,
            ),
            build_spec=codebuild.BuildSpec.from_source_filename(ModelRuntime.STAGING_BUILDSPEC),
            source=codebuild.Source.s3(
                bucket=self._build_source.bucket, path=self._build_source.s3_object_key
            ),
            environment_variables={
                "ARTIFACTS_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._artifacts_bucket.bucket_name
                ),
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            timeout=Duration.minutes(ModelRuntime.STAGING_TIMEOUT_MINUTES),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    enabled=True, log_group=self._staging_log_group
                )
            ),
        )

    def _build_worker(
        self, construct_id: str, short: str, handler: str, description: str, env: dict[str, str]
    ) -> PythonLambdaConstruct:
        """A build Lambda from the shared ``runtime`` asset with the models-runtime layer."""
        return self._factory.worker_function(
            construct_id,
            entry=self._runtime_asset,
            handler=handler,
            layers_extra=[self._models_runtime_layer],
            function_name=ModelRuntime.function_name(short),
            description=description,
            profile=LambdaProfiles.BACKGROUND,
            environment_variables={
                "MODELS_RUNTIME_TABLE_NAME": self._table_name,
                "RESOURCE_PREFIX": self._prefix,
                "ENVIRONMENT": self._env,
                **env,
            },
        )

    def _artifact_reads(self, *prefixes: str) -> list[iam.PolicyStatement]:
        """Verifier actions on exact prefixes, plus the key through S3 for them.

        ``ListBucket`` on the same prefixes is what makes a missing object read as
        ``NoSuchKey``. Without it S3 answers ``AccessDenied`` for a key that does not exist,
        and a verifier that probes for an optional result (the finalizer's failure path
        reads a staging result that a run which failed before staging never wrote) cannot
        tell "absent" from "refused" and fails itself.
        """
        objects = [self._artifacts_bucket.arn_for_objects(f"{p}*") for p in prefixes]
        return [
            iam.PolicyStatement(
                sid="ListArtifactPrefixes",
                actions=["s3:ListBucket"],
                resources=[self._artifacts_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": [f"{p}*" for p in prefixes]}},
            ),
            iam.PolicyStatement(
                sid="VerifyArtifactObjects",
                actions=[
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:GetObjectAttributes",
                    "s3:GetObjectVersionAttributes",
                ],
                resources=objects,
            ),
            iam.PolicyStatement(
                sid="ArtifactsKeyThroughS3",
                actions=["kms:Decrypt"],
                resources=[self._kms_key.key_arn],
                conditions={
                    **self._via("s3"),
                    "StringLike": {"kms:EncryptionContext:aws:s3:arn": objects},
                },
            ),
        ]

    def _create_build_role_manager(self) -> PythonLambdaConstruct:
        boundary_arn = self._boundary.managed_policy_arn
        fn = self._build_worker(
            "BuildRoleManagerFn",
            ModelRuntime.BUILD_ROLE_MANAGER_FUNCTION,
            ModelRuntime.BUILD_ROLE_MANAGER_HANDLER,
            "Creates, registers and deletes the per-run staging role",
            {
                "AWS_PARTITION": Aws.PARTITION,
                "MODELCTL_ACCOUNT_ID": self.account,
                "MODELCTL_BOUNDARY_ARN": boundary_arn,
                "MODELCTL_STAGING_PROJECT_ARN": self._project_arn(self._staging_project_name),
                "MODELCTL_STAGING_LOG_GROUP_ARN": self._arn(
                    "logs", f"log-group:/aws/codebuild/{self._staging_project_name}"
                ),
                "MODELCTL_ARTIFACTS_BUCKET": self._artifacts_bucket.bucket_name,
                "MODELCTL_KMS_KEY_ARN": self._kms_key.key_arn,
                "MODELCTL_BUILD_SOURCE_BUCKET": self._build_source.s3_bucket_name,
                "MODELCTL_BUILD_SOURCE_KEY": self._build_source.s3_object_key,
                # Named in a preflight role's policy by exact ARN, only when the run uses
                # the token; the role manager itself can never read it.
                "MODELCTL_HUB_TOKEN_SECRET_ARN": self._hub_secret.secret_arn,
            },
        )
        build_roles = self._build_role_pattern
        bounded = {"StringEquals": {"iam:PermissionsBoundary": boundary_arn}}
        for statement in (
            # CreateRole and PutRolePolicy only on a role carrying exactly the boundary;
            # no PassRole, no AssumeRole and no *PermissionsBoundary action at all.
            iam.PolicyStatement(
                sid="CreateBoundedBuildRoles",
                actions=["iam:CreateRole", "iam:PutRolePolicy"],
                resources=[build_roles],
                conditions=bounded,
            ),
            iam.PolicyStatement(
                sid="ManageBuildRoles",
                actions=["iam:DeleteRolePolicy", "iam:DeleteRole", "iam:GetRole", "iam:TagRole"],
                resources=[build_roles],
            ),
            # The PLATFORM registry rows live in the models-runtime table.
            iam.PolicyStatement(
                sid="RegistryRows",
                actions=["dynamodb:PutItem", "dynamodb:DeleteItem"],
                resources=[self._table_arn],
            ),
            iam.PolicyStatement(
                sid="TableKeyThroughDynamoDb",
                actions=["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("dynamodb"),
            ),
        ):
            fn.add_to_role_policy(statement)
        return fn

    def _create_build_resolver(self) -> PythonLambdaConstruct:
        fn = self._build_worker(
            "BuildResolverFn",
            ModelRuntime.BUILD_RESOLVER_FUNCTION,
            ModelRuntime.BUILD_RESOLVER_HANDLER,
            "Resolves which images and bundle an ArtifactSet still needs",
            {
                "MODELCTL_ARTIFACTS_BUCKET": self._artifacts_bucket.bucket_name,
                "MODELCTL_IMAGES_REPOSITORY": self._repository_name,
            },
        )
        self._table.grant_read_write_data(fn.function)
        for statement in self._artifact_reads("models/"):
            fn.add_to_role_policy(statement)
        # A generated Hub package's manifest, written into the run's scratch prefix for
        # staging to read; the run role can read only its own prefix.
        manifests = self._artifacts_bucket.arn_for_objects(
            f"{ModelRuntime.STAGING_PREFIX}*/manifest.json"
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteGeneratedManifests", actions=["s3:PutObject"], resources=[manifests]
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="GeneratedManifestsKey",
                actions=["kms:GenerateDataKey"],
                resources=[self._kms_key.key_arn],
                conditions={
                    **self._via("s3"),
                    "StringLike": {"kms:EncryptionContext:aws:s3:arn": [manifests]},
                },
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeModelImages",
                actions=["ecr:DescribeImages"],
                resources=[self._repository_arn],
            )
        )
        return fn

    def _create_build_finalizer(self) -> PythonLambdaConstruct:
        fn = self._build_worker(
            "BuildFinalizerFn",
            ModelRuntime.BUILD_FINALIZER_FUNCTION,
            ModelRuntime.BUILD_FINALIZER_HANDLER,
            "Verifies builds, writes ArtifactSet receipts and hands off",
            {
                "AWS_PARTITION": Aws.PARTITION,
                "MODELCTL_ACCOUNT_ID": self.account,
                "MODELCTL_ARTIFACTS_BUCKET": self._artifacts_bucket.bucket_name,
                "MODELCTL_IMAGES_REPOSITORY": self._repository_name,
                "MODELCTL_IMAGES_REPOSITORY_URI": self._repository.repository_uri,
                "MODELCTL_IMAGE_ROLE_ARN": self._image_role.role_arn,
                "MODELCTL_IMAGE_PROJECT_AMD64": self._image_projects["amd64"].project_name,
                "MODELCTL_IMAGE_PROJECT_ARM64": self._image_projects["arm64"].project_name,
                "MODELCTL_STAGING_PROJECT_NAME": self._staging_project_name,
                "MODELCTL_BUILD_ROLE_MANAGER_FUNCTION_NAME": (
                    self._build_role_manager.function.function_name
                ),
                ModelRuntime.DEPLOY_MODEL_FUNCTION_ENV: self._deploy_model.function.function_name,
            },
        )
        self._table.grant_read_write_data(fn.function)
        for statement in self._artifact_reads("models/", ModelRuntime.STAGING_PREFIX):
            fn.add_to_role_policy(statement)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="VerifyBuilds",
                actions=["codebuild:BatchGetBuilds"],
                resources=[
                    *(p.project_arn for p in self._image_projects.values()),
                    self._project_arn(self._staging_project_name),
                ],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeModelImages",
                actions=["ecr:DescribeImages"],
                resources=[self._repository_arn],
            )
        )
        # The two hand-offs: delete the run's role, then send Deployments to the worker.
        self._build_role_manager.function.grant_invoke(fn.function)
        self._deploy_model.function.grant_invoke(fn.function)
        return fn

    def _create_build_state_machine(self) -> sfn.StateMachine:
        """``modelctl-build``: resolve, images (.sync), role, staging (.sync), finalize."""
        request = {f"{k}.$": f"$.{k}" for k in _BUILD_REQUEST_FIELDS}
        lambda_retry: dict[str, Any] = {
            "errors": [
                "Lambda.ServiceException",
                "Lambda.AWSLambdaException",
                "Lambda.SdkClientException",
                "Lambda.TooManyRequestsException",
            ],
            "interval": Duration.seconds(2),
            "max_attempts": 3,
            "backoff_rate": 2.0,
        }

        def invoke(construct_id: str, fn: PythonLambdaConstruct, payload: dict[str, Any], out: str):
            task = tasks.LambdaInvoke(
                self,
                construct_id,
                lambda_function=fn.function,
                payload=sfn.TaskInput.from_object(payload),
                payload_response_only=True,
                result_path=out,
            )
            task.add_retry(**lambda_retry)
            return task

        record_failure = invoke(
            "RecordFailure",
            self._build_finalizer,
            {"action": "fail", **request, "error.$": "$.error", "role.$": "$.role"},
            "$.result",
        ).next(sfn.Fail(self, "BuildFailed", error="ModelBuildFailed"))

        def catch(state: Any) -> Any:
            state.add_catch(record_failure, errors=["States.ALL"], result_path="$.error")
            return state

        # Every later payload names $.staging and $.role, so they start out empty.
        defaults = sfn.Pass(
            self,
            "Defaults",
            parameters={
                **request,
                "staging": {"buildId": ""},
                "role": {"roleName": "", "roleArn": ""},
            },
        )
        resolve = catch(invoke("Resolve", self._build_resolver, request, "$.plan"))

        # ── images: one .sync build per needed key, on its architecture's project ──
        image = {
            "IMAGE_ID": "$.image.imageId",
            "IMAGE_VERSION": "$.image.imageVersion",
            "IMAGE_CONTRACT": "$.image.contract",
            "ARCH": "$.image.arch",
            "EXPECTED_SOURCE_HASH": "$.image.sourceHash",
            "RUN_ID": "$.runId",
        }
        finalize_image = invoke(
            "FinalizeImage",
            self._build_finalizer,
            {
                "action": "image",
                **request,
                "imageKey.$": "$.image.imageKey",
                "tag.$": "$.image.tag",
                "sourceHash.$": "$.image.sourceHash",
                "buildId.$": "$.build.buildId",
            },
            "$.result",
        ).next(
            sfn.Choice(self, "ImageVerified")
            .when(
                sfn.Condition.string_equals("$.result.status", "failed"),
                sfn.Fail(self, "ImageRejected", error="ModelImageRejected"),
            )
            .otherwise(sfn.Succeed(self, "ImageRecorded"))
        )
        choose = sfn.Choice(self, "NeedsImageBuild")
        for arch, project in self._image_projects.items():
            build = tasks.CodeBuildStartBuild(
                self,
                f"BuildImage{arch.capitalize()}",
                project=project,
                integration_pattern=sfn.IntegrationPattern.RUN_JOB,
                environment_variables_override={
                    k: codebuild.BuildEnvironmentVariable(value=sfn.JsonPath.string_at(v))
                    for k, v in image.items()
                },
                result_selector={"buildId.$": "$.Build.Id"},
                result_path="$.build",
                task_timeout=sfn.Timeout.duration(
                    Duration.minutes(ModelRuntime.IMAGE_BUILD_TIMEOUT_MINUTES + 10)
                ),
            )
            choose.when(
                sfn.Condition.and_(
                    sfn.Condition.boolean_equals("$.image.build", True),
                    sfn.Condition.string_equals("$.image.arch", arch),
                ),
                build.next(finalize_image),
            )
        choose.otherwise(sfn.Pass(self, "ImageCurrent"))
        images = sfn.Map(
            self,
            "BuildImages",
            items_path="$.plan.images",
            max_concurrency=2,
            item_selector={**request, "image.$": "$$.Map.Item.Value"},
            result_path=sfn.JsonPath.DISCARD,
        )
        images.item_processor(choose)
        catch(images)

        # ── the bundle: ephemeral role, then .sync with serviceRoleOverride ──
        create_role = catch(
            invoke(
                "CreateBuildRole",
                self._build_role_manager,
                {
                    "action": "create",
                    "runId.$": "$.runId",
                    "installationId.$": "$.installationId",
                    "version.$": "$.version",
                    "withToken.$": "$.plan.hubToken",
                },
                "$.role",
            )
        )

        # The L2 CodeBuildStartBuild has no serviceRoleOverride/idempotencyToken, so the
        # optimized integration is written out (Parameters pass through to StartBuild).
        def staging_state(construct_id: str, token: bool) -> Any:
            return sfn.CustomState(
                self,
                construct_id,
                state_json={
                    "Type": "Task",
                    "Resource": f"arn:{Aws.PARTITION}:states:::codebuild:startBuild.sync",
                    "Parameters": {
                        "ProjectName": self._staging_project_name,
                        # LARGE, or 2XLARGE for a heavy export recipe (the resolver decides).
                        "ComputeTypeOverride.$": "$.plan.stagingComputeType",
                        "ServiceRoleOverride.$": "$.role.roleArn",
                        "IdempotencyToken.$": "$.runId",
                        "EnvironmentVariablesOverride": [
                            {"Name": name, "Type": "PLAINTEXT", "Value.$": path}
                            for name, path in (
                                ("MODEL_ID", "$.plan.modelId"),
                                ("MODEL_VERSION", "$.version"),
                                ("INSTALLATION_ID", "$.installationId"),
                                ("RUN_ID", "$.runId"),
                                ("MANIFEST_KEY", "$.plan.manifestKey"),
                            )
                        ]
                        + (
                            # A gated Hub model only: the run role can read exactly
                            # this secret, and only for this run.
                            [
                                {
                                    "Name": "HF_TOKEN",
                                    "Type": "SECRETS_MANAGER",
                                    "Value": self._hub_secret.secret_arn,
                                }
                            ]
                            if token
                            else []
                        ),
                    },
                    "ResultSelector": {"buildId.$": "$.Build.Id"},
                    "ResultPath": "$.staging",
                    "TimeoutSeconds": (ModelRuntime.STAGING_TIMEOUT_MINUTES + 10) * 60,
                },
            )

        stage_plain = staging_state("StageBundle", token=False)
        stage_token = staging_state("StageBundleWithToken", token=True)
        # IAM is eventually consistent: CodeBuild may refuse a role created seconds ago
        # as not assumable. Bounded exponential backoff; the idempotency token
        # makes a retry that did start a build return that same build.
        for stage in (stage_plain, stage_token):
            stage.add_retry(
                errors=list(ModelRuntime.BUILD_ROLE_RETRY_ERRORS),
                interval=Duration.seconds(ModelRuntime.BUILD_ROLE_RETRY_INTERVAL_SECONDS),
                max_attempts=ModelRuntime.BUILD_ROLE_RETRY_MAX_ATTEMPTS,
                backoff_rate=2.0,
                max_delay=Duration.seconds(ModelRuntime.BUILD_ROLE_RETRY_MAX_DELAY_SECONDS),
            )
            catch(stage)

        finalize = catch(
            invoke(
                "Finalize",
                self._build_finalizer,
                {
                    "action": "finalize",
                    **request,
                    "stageBundle.$": "$.plan.stageBundle",
                    "bundleRequired.$": "$.plan.bundleRequired",
                    "buildId.$": "$.staging.buildId",
                    "role.$": "$.role",
                },
                "$.result",
            )
        ).next(
            sfn.Choice(self, "ArtifactsVerified")
            .when(
                sfn.Condition.string_equals("$.result.status", "failed"),
                sfn.Fail(self, "ArtifactsRejected", error="ModelArtifactsRejected"),
            )
            .otherwise(sfn.Succeed(self, "ArtifactSetReady"))
        )
        needs_bundle = (
            sfn.Choice(self, "NeedsStaging")
            .when(
                sfn.Condition.boolean_equals("$.plan.stageBundle", True),
                create_role.next(
                    sfn.Choice(self, "StagingUsesHubToken")
                    .when(
                        sfn.Condition.boolean_equals("$.plan.hubToken", True),
                        stage_token.next(finalize),
                    )
                    .otherwise(stage_plain.next(finalize))
                ),
            )
            .otherwise(finalize)
        )
        definition = defaults.next(resolve).next(images).next(needs_bundle)

        log_group = logs.LogGroup(
            self,
            "BuildStateMachineLogs",
            log_group_name=f"/aws/vendedlogs/states/{self._build_name(ModelRuntime.BUILD_STATE_MACHINE)}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        machine = sfn.StateMachine(
            self,
            "BuildStateMachine",
            state_machine_name=self._build_name(ModelRuntime.BUILD_STATE_MACHINE),
            state_machine_type=sfn.StateMachineType.STANDARD,
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            # images (90 min) + staging (180 min) + slack; the reconcile job covers stalls.
            timeout=Duration.hours(6),
            logs=sfn.LogOptions(
                destination=log_group, level=sfn.LogLevel.ALL, include_execution_data=False
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )
        # The custom .sync task: start/stop/get the staging project, the managed rule,
        # and PassRole ONLY for this deployment's ephemeral build roles, to CodeBuild.
        for statement in (
            iam.PolicyStatement(
                sid="StagingBuildSync",
                actions=["codebuild:StartBuild", "codebuild:StopBuild", "codebuild:BatchGetBuilds"],
                resources=[self._project_arn(self._staging_project_name)],
            ),
            iam.PolicyStatement(
                sid="CodeBuildSyncRule",
                actions=["events:PutTargets", "events:PutRule", "events:DescribeRule"],
                resources=[self._arn("events", f"rule/{ModelRuntime.SFN_CODEBUILD_SYNC_RULE}")],
            ),
            iam.PolicyStatement(
                sid="PassEphemeralBuildRoles",
                actions=["iam:PassRole"],
                resources=[self._build_role_pattern],
                conditions={"StringEquals": {"iam:PassedToService": "codebuild.amazonaws.com"}},
            ),
        ):
            machine.add_to_role_policy(statement)
        return machine

    def _create_preflight_finalizer(self) -> PythonLambdaConstruct:
        """The trusted end of ``modelctl-preflight``: verify, record, delete."""
        fn = self._build_worker(
            "PreflightFinalizerFn",
            ModelRuntime.PREFLIGHT_FINALIZER_FUNCTION,
            ModelRuntime.PREFLIGHT_FINALIZER_HANDLER,
            "Verifies Hub preflight and token-check builds and records their result",
            {
                "AWS_PARTITION": Aws.PARTITION,
                "MODELCTL_ACCOUNT_ID": self.account,
                "MODELCTL_ARTIFACTS_BUCKET": self._artifacts_bucket.bucket_name,
                "MODELCTL_STAGING_PROJECT_NAME": self._staging_project_name,
                "MODELCTL_BUILD_ROLE_MANAGER_FUNCTION_NAME": (
                    self._build_role_manager.function.function_name
                ),
            },
        )
        self._table.grant_read_write_data(fn.function)
        for statement in self._artifact_reads(ModelRuntime.STAGING_PREFIX):
            fn.add_to_role_policy(statement)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="VerifyPreflightBuilds",
                actions=["codebuild:BatchGetBuilds"],
                resources=[self._project_arn(self._staging_project_name)],
            )
        )
        self._build_role_manager.function.grant_invoke(fn.function)
        return fn

    def _create_preflight_state_machine(self) -> sfn.StateMachine:
        """``modelctl-preflight``: role, ``VET_ONLY``/``TOKEN_CHECK`` build, finalize.

        The API can only start it. The build is the only step that reaches the Hub, and it
        receives the Hub import token as a ``SECRETS_MANAGER`` variable only on the branch
        for a run the API marked ``withToken`` (a ``valid`` token, or a token check).
        """
        lambda_retry: dict[str, Any] = {
            "errors": [
                "Lambda.ServiceException",
                "Lambda.AWSLambdaException",
                "Lambda.SdkClientException",
                "Lambda.TooManyRequestsException",
            ],
            "interval": Duration.seconds(2),
            "max_attempts": 3,
            "backoff_rate": 2.0,
        }

        def invoke(construct_id: str, fn: PythonLambdaConstruct, payload: dict[str, Any], out: str):
            task = tasks.LambdaInvoke(
                self,
                construct_id,
                lambda_function=fn.function,
                payload=sfn.TaskInput.from_object(payload),
                payload_response_only=True,
                result_path=out,
            )
            task.add_retry(**lambda_retry)
            return task

        record_failure = invoke(
            "PreflightRecordFailure",
            self._preflight_finalizer,
            {
                "action": "fail",
                "mode.$": "$.mode",
                "runId.$": "$.runId",
                "preflightId.$": "$.preflightId",
                "error.$": "$.error",
            },
            "$.result",
        ).next(sfn.Fail(self, "PreflightFailed", error="ModelPreflightFailed"))

        def catch(state: Any) -> Any:
            state.add_catch(record_failure, errors=["States.ALL"], result_path="$.error")
            return state

        create_role = catch(
            invoke(
                "PreflightCreateRole",
                self._build_role_manager,
                {
                    "action": "create-preflight",
                    "runId.$": "$.runId",
                    "preflightId.$": "$.preflightId",
                    "withToken.$": "$.withToken",
                },
                "$.role",
            )
        )
        plain = [
            {"Name": name, "Type": "PLAINTEXT", "Value.$": path}
            for name, path in (
                ("MODELCTL_MODE", "$.mode"),
                ("RUN_ID", "$.runId"),
                ("HUB_REPO", "$.repo"),
                ("HUB_REVISION", "$.revision"),
                ("HUB_PROFILE", "$.profile"),
                ("HUB_LICENSE_OVERRIDE", "$.licenseOverride"),
            )
        ]
        token_var = {
            "Name": "HF_TOKEN",
            "Type": "SECRETS_MANAGER",
            "Value": self._hub_secret.secret_arn,
        }

        def build(construct_id: str, env_vars: list[dict[str, Any]]) -> Any:
            state = sfn.CustomState(
                self,
                construct_id,
                state_json={
                    "Type": "Task",
                    "Resource": f"arn:{Aws.PARTITION}:states:::codebuild:startBuild.sync",
                    "Parameters": {
                        "ProjectName": self._staging_project_name,
                        "ServiceRoleOverride.$": "$.role.roleArn",
                        "IdempotencyToken.$": "$.runId",
                        "EnvironmentVariablesOverride": env_vars,
                    },
                    "ResultSelector": {"buildId.$": "$.Build.Id"},
                    "ResultPath": "$.staging",
                    "TimeoutSeconds": ModelRuntime.PREFLIGHT_TIMEOUT_MINUTES * 60,
                },
            )
            # A freshly created role is not yet assumable by CodeBuild (IAM propagation).
            state.add_retry(
                errors=list(ModelRuntime.BUILD_ROLE_RETRY_ERRORS),
                interval=Duration.seconds(ModelRuntime.BUILD_ROLE_RETRY_INTERVAL_SECONDS),
                max_attempts=ModelRuntime.BUILD_ROLE_RETRY_MAX_ATTEMPTS,
                backoff_rate=2.0,
                max_delay=Duration.seconds(ModelRuntime.BUILD_ROLE_RETRY_MAX_DELAY_SECONDS),
            )
            return catch(state)

        finalize_payload = {
            "runId.$": "$.runId",
            "preflightId.$": "$.preflightId",
            "buildId.$": "$.staging.buildId",
        }
        finalize = (
            sfn.Choice(self, "PreflightMode")
            .when(
                sfn.Condition.string_equals("$.mode", "token-check"),
                catch(
                    invoke(
                        "FinalizeTokenCheck",
                        self._preflight_finalizer,
                        {"action": "token", **finalize_payload},
                        "$.result",
                    )
                ),
            )
            .otherwise(
                catch(
                    invoke(
                        "FinalizeVetting",
                        self._preflight_finalizer,
                        {"action": "vet", **finalize_payload},
                        "$.result",
                    )
                )
            )
        )
        with_token = build("PreflightBuildWithToken", [*plain, token_var]).next(finalize)
        without_token = build("PreflightBuild", plain).next(finalize)
        definition = create_role.next(
            sfn.Choice(self, "UsesHubToken")
            .when(sfn.Condition.boolean_equals("$.withToken", True), with_token)
            .otherwise(without_token)
        )
        name = self._build_name(ModelRuntime.PREFLIGHT_STATE_MACHINE)
        log_group = logs.LogGroup(
            self,
            "PreflightStateMachineLogs",
            log_group_name=f"/aws/vendedlogs/states/{name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        machine = sfn.StateMachine(
            self,
            "PreflightStateMachine",
            state_machine_name=name,
            state_machine_type=sfn.StateMachineType.STANDARD,
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            timeout=Duration.minutes(ModelRuntime.PREFLIGHT_TIMEOUT_MINUTES + 15),
            logs=sfn.LogOptions(
                destination=log_group, level=sfn.LogLevel.ALL, include_execution_data=False
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )
        for statement in (
            iam.PolicyStatement(
                sid="PreflightBuildSync",
                actions=["codebuild:StartBuild", "codebuild:StopBuild", "codebuild:BatchGetBuilds"],
                resources=[self._project_arn(self._staging_project_name)],
            ),
            iam.PolicyStatement(
                sid="CodeBuildSyncRule",
                actions=["events:PutTargets", "events:PutRule", "events:DescribeRule"],
                resources=[self._arn("events", f"rule/{ModelRuntime.SFN_CODEBUILD_SYNC_RULE}")],
            ),
            iam.PolicyStatement(
                sid="PassEphemeralBuildRoles",
                actions=["iam:PassRole"],
                resources=[self._build_role_pattern],
                conditions={"StringEquals": {"iam:PassedToService": "codebuild.amazonaws.com"}},
            ),
        ):
            machine.add_to_role_policy(statement)
        return machine

    def _create_api(self) -> ApiLambdaConstruct:
        """``modelctl-api`` at ``/models/runtime`` and ``/models/runtime/{proxy+}``."""
        prefix, env = self._prefix, self._env
        rest_api = BaseApiGateway.import_rest_api(
            self, "SharedApi", resource_prefix=prefix, environment=env, deploy_time=True
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(prefix, env)
        )
        # `/models` belongs to ModelsServiceStack; API Gateway refuses a second sibling
        # of that name, so attach beneath the existing resource by id.
        models_resource = apigw.Resource.from_resource_attributes(
            self,
            "ModelsResource",
            resource_id=ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.models_api_resource_id(prefix, env)
            ),
            rest_api=rest_api,
            path="/models",
        )
        api = self._factory.api_function(
            "ModelctlApi",
            entry=self._runtime_asset,
            handler=API_HANDLER,
            layers_extra=[self._models_runtime_layer],
            resource_path=ModelRuntime.API_RESOURCE_PATH,
            function_name=ModelRuntime.function_name(ModelRuntime.API_FUNCTION),
            parent_resource=models_resource,
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Runtime model admin API (/models/runtime*)",
            environment_variables={
                # Location attach: PLATFORM satellite records live in Config.
                "CONFIG_TABLE_NAME": ResourceNames.table_name("config", self._env, self._prefix),
                "MODELS_RUNTIME_TABLE_NAME": self._table_name,
                # A preview runs the driver's own ``validate`` for this deployment:
                # the same acceptance inputs the worker has, never more in production.
                ModelRuntime.EXPERIMENTAL_DRIVERS_ENV: ",".join(
                    ()
                    if env in ModelRuntime.PRODUCTION_ENVIRONMENTS
                    else tuple(self._props.experimental_drivers)
                ),
                "RESOURCE_PREFIX": prefix,
                "ENVIRONMENT": env,
                # Install and upgrade start modelctl-build (API → state machine → worker); the build's finalizer hands the Deployments on.
                ModelRuntime.BUILD_STATE_MACHINE_ENV: (self._build_state_machine.state_machine_arn),
                # Delete-version, uninstall and retry build nothing and still hand off to
                # the worker asynchronously.
                ModelRuntime.DEPLOY_MODEL_FUNCTION_ENV: self._deploy_model.function.function_name,
                # POST …/locations/<id>/probe hands off to the location worker.
                "MODELCTL_LOCATIONS_FUNCTION_NAME": self._locations.worker.function.function_name,
                # Hub preflights and the Hub import token: the API may
                # start modelctl-preflight and write the secret, never read it.
                "MODELCTL_PREFLIGHT_STATE_MACHINE_ARN": (
                    self._preflight_state_machine.state_machine_arn
                ),
                "MODELCTL_HUB_TOKEN_SECRET_ARN": self._hub_secret.secret_arn,
                "MODELS_HUGGINGFACE_ADMIN_IMPORT": (
                    "true" if self._props.hub_admin_import else "false"
                ),
            },
        )
        self._preflight_state_machine.grant_start_execution(api.function)
        # Location attach: read a PLATFORM satellite and write its
        # model_runtime extension in the attach transaction. Only the TENANT#PLATFORM partition.
        config_table = ResourceNames.table_name("config", self._env, self._prefix)
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PlatformSatelliteAttach",
                actions=["dynamodb:Query", "dynamodb:UpdateItem", "dynamodb:ConditionCheckItem"],
                resources=[self._arn("dynamodb", f"table/{config_table}")],
                conditions={
                    "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["TENANT#PLATFORM"]}
                },
            )
        )
        # A preview refuses an instance type the region does not offer for endpoints (Service
        # Quotas lists an endpoint quota for exactly the offered types, task 0.7) and states its
        # on-demand rate from the Price List. Read-only, no resource scoping.
        # Storage estimates: an image's size in home's repository.
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ImageSizesForEstimates",
                actions=["ecr:DescribeImages"],
                resources=[self._repository_arn],
            )
        )
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EndpointInstanceOfferingAndPrice",
                actions=["servicequotas:ListServiceQuotas", "pricing:GetProducts"],
                resources=["*"],
            )
        )
        # A pooled install's preview names pool types whose endpoint quota is used up: the
        # live endpoints and what each holds (read-only; ListEndpoints takes no resource).
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EndpointQuotaUsageList",
                actions=["sagemaker:ListEndpoints"],
                resources=["*"],
            )
        )
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EndpointQuotaUsageRead",
                actions=["sagemaker:DescribeEndpoint", "sagemaker:DescribeEndpointConfig"],
                resources=[
                    self._arn("sagemaker", "endpoint/*"),
                    self._arn("sagemaker", "endpoint-config/*"),
                ],
            )
        )
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteHubImportToken",
                actions=["secretsmanager:PutSecretValue"],
                resources=[self._hub_secret.secret_arn],
            )
        )
        api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="HubImportTokenKeyForWrite",
                actions=["kms:GenerateDataKey", "kms:Encrypt"],
                resources=[self._kms_key.key_arn],
                conditions=self._via("secretsmanager"),
            )
        )
        # Install, upgrade, delete-version, uninstall, retry and previews write the table
        # (conditional transactions, ``REQUEST#`` and ``PREVIEW#`` items, task 1.5).
        self._table.grant_read_write_data(api.function)
        self._build_state_machine.grant_start_execution(api.function)
        # The asynchronous hand-off of delete-version, uninstall and retry, to exactly
        # this worker. Install and upgrade never invoke it (the build does).
        self._deploy_model.function.grant_invoke(api.function)
        self._locations.worker.function.grant_invoke(api.function)
        # The search intent router is a platform singleton Search needs: the API installs it
        # on its first run after a deploy and moves it to each newer shipped release. A run
        # with the model installed and current writes nothing.
        events.Rule(
            self,
            "PlatformModelsRule",
            rule_name=ModelRuntime.name(ModelRuntime.PLATFORM_MODELS_RULE, self._env, self._prefix),
            description=(
                "Install and upgrade the platform-bound runtime models (the search intent router,)"
            ),
            schedule=events.Schedule.rate(
                Duration.minutes(ModelRuntime.PLATFORM_MODELS_RATE_MINUTES)
            ),
            targets=[
                targets.LambdaFunction(
                    api.function,
                    event=events.RuleTargetInput.from_object(
                        dict(ModelRuntime.PLATFORM_MODELS_INPUT)
                    ),
                )
            ],
        )
        if self._props.event_bus_name:
            # A location change can move a followLocationSet selector's resolution: the
            # API evaluates the new plan with the package and driver checks of a preview.
            app_bus_rule(
                self,
                "ReplanRule",
                rule_name=ModelRuntime.name(ModelRuntime.REPLAN_RULE, self._env, self._prefix),
                description=(
                    "Location changes to modelctl-api, which re-plans followLocationSet models"
                ),
                event_bus=events.EventBus.from_event_bus_name(
                    self, "ReplanBus", self._props.event_bus_name
                ),
                event_pattern=events.EventPattern(
                    source=["media-lake.models"],
                    detail_type=list(ModelRuntime.REPLAN_DETAIL_TYPES),
                ),
                targets=[AppBusTarget.function(api.function)],
            )
        if self._props.event_bus_name:
            # Mutation audit events: the platform bus, source media-lake.models, tenant
            # PLATFORM, like the worker's.
            api.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AuditEventsToPlatformBus",
                    actions=["events:PutEvents"],
                    resources=[self._event_bus_arn],
                )
            )

        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=prefix,
            environment=env,
            stack_label="ModelRuntimeStack",
            depends_on=[api],
        )
        return api

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def table(self) -> dynamodb.ITableV2:
        return self._table

    @property
    def artifacts_bucket(self) -> s3.Bucket:
        return self._artifacts_bucket

    @property
    def images_repository(self) -> ecr.Repository:
        return self._repository

    @property
    def sagemaker_exec_role(self) -> iam.Role:
        return self._exec_role

    @property
    def boundary(self) -> iam.ManagedPolicy:
        return self._boundary

    @property
    def deploy_model(self) -> PythonLambdaConstruct:
        return self._deploy_model

    @property
    def api(self) -> ApiLambdaConstruct | None:
        return self._api

    @property
    def build_state_machine(self) -> sfn.StateMachine:
        return self._build_state_machine

    @property
    def staging_project(self) -> codebuild.Project:
        return self._staging_project

    @property
    def image_projects(self) -> dict[str, codebuild.Project]:
        return dict(self._image_projects)


__all__ = [
    "API_HANDLER",
    "MODELS_RUNTIME_LAYER",
    "ModelRuntimeStack",
    "ModelRuntimeStackProps",
    "home_enabled_drivers",
    "load_table_schema",
    "table_props_from_definition",
    "validate_name_segments",
]
