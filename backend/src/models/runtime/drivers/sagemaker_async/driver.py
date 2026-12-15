"""The ``sagemaker-async`` runtime driver.

One instance serves one location (:class:`SageMakerAsyncSettings`). The deploy worker
owns locks, deadlines and status transitions; this driver owns every platform call:

* ``validate`` — acceptance and environment, the location's enabled drivers, the config
  schema, the ``imageKey`` contract and architecture (and the instance family's), the
  capability policy for the accelerator the instance types imply. No side effects.
* ``plan`` — deterministic steps with the full request of each call:
  ``create_model``, ``create_endpoint_config``, ``create_endpoint`` and, once the
  endpoint is ``InService``, ``register_scaling``, ``put_policies`` and one
  ``put_alarm`` per alarm. Names come from :mod:`.names`; quota requests are one per
  instance type.
* ``provision`` — Describe before every Create; a resource that exists with this
  deployment's ownership tags and the same content is reused, anything else holding
  the name is ``NAME_CONFLICT``. Every registry row is written (``register_platform``,
  ``service="models"``) BEFORE its create call. A ``Failed`` endpoint is deleted, waited
  for until not found, and created again.
* ``observe`` / ``probe`` — ``DescribeEndpoint`` normalized by :mod:`.classify`.
* ``upgrade`` / :meth:`SageMakerAsyncDriver.upgrade_outcome` — the endpoint upgrade.
* ``drain`` — no platform call; stops routes through the :class:`RoutingGate`, waits the
  routing TTL and returns the in-flight bound.
* ``delete`` — in the cleanup adapter's order, verified by existence probes; returns
  the rows it could not verify (``cleanup_pending``).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

from ...capability_policy import PolicyDecision, ProfileClass
from ...capability_policy import check as check_capabilities
from ...driver_registry import DriverEntry, DriverRegistry, load_registry
from ...errors import DriverError, ErrorCode, NamingError, RuntimeModelError
from ..base import (
    Capacity,
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
    LatencyEstimate,
    Location,
    Observed,
    Plan,
    PlanStep,
    ProbeResult,
    QuotaRequest,
    RegistryRow,
    RuntimeDriver,
    TargetDescriptor,
    check_driver_use,
)
from . import scaling
from .classify import (
    DEFAULT_LAUNCH_DEADLINE_SECONDS,
    classify_failure,
    launch_state,
    phase_for_status,
)
from .cleanup import (
    CLEANUP_ORDER,
    DEFAULT_ENDPOINT_WAIT_SECONDS,
    SageMakerCleanup,
    target_extra,
)
from .clients import SageMakerClients, is_not_found
from .invocation import RoutingGate, SageMakerInvocation, TableRoutingGate
from .names import (
    VARIANT_NAME,
    DeploymentNames,
    IoPaths,
    PhysicalName,
    content_hash,
    deployment_names,
    io_paths,
)
from .quota_cost import (
    QUOTA_SERVICE,
    SageMakerQuotaCost,
    endpoint_headroom,
    endpoint_quota_name,
    usable_pool,
)
from .results import (
    SageMakerDrainResult,
    SageMakerObserved,
    SageMakerProvisionResult,
    SageMakerUpgradeResult,
    UpgradeState,
)
from .settings import (
    RESOURCE_OWNER_VALUE,
    TAG_DEPLOYMENT,
    TAG_LOCATION,
    TAG_RESOURCE_OWNER,
    SageMakerAsyncSettings,
)

_logger = Logger(service="modelctl-deploy-model", child=True)

__all__ = [
    "BUNDLE_DIGEST_ENV",
    "DRIVER_ID",
    "OFFLINE_ENV",
    "Op",
    "SageMakerAsyncDriver",
    "accelerator_for",
    "is_graviton",
]

DRIVER_ID = "sagemaker-async"
VERSION_RANGE = ">=1.0.0 <2.0.0"
REGISTRY_SERVICE = "models"
#: A ``provisioning`` Deployment's deadline is the provision timeout + 30 min.
PROVISION_GRACE_SECONDS = 30 * 60
#: The consumer descriptor cache TTL a drain waits out.
DEFAULT_ROUTE_TTL_SECONDS = 60
#: How far back the async backlog must read zero before a drain ends early.
IDLE_LOOKBACK_MINUTES = 5
#: ``ProductionVariant.VariantInstanceProvisionTimeoutInSeconds`` bounds (boto3 model).
_PROVISION_TIMEOUT_RANGE = (300, 3600)

#: Defense in depth; the isolated subnets, endpoint policy, SG and IAM enforce.
OFFLINE_ENV: dict[str, str] = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
}
#: The single startup trust anchor the serving entrypoint verifies the bundle against.
BUNDLE_DIGEST_ENV = "MEDIALAKE_BUNDLE_DIGEST"

_BUNDLE_DIGEST = re.compile(r"/bundles/sha256/(?P<digest>[0-9a-f]{64})/?$")
_IMAGE_BY_DIGEST = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")
_IN_PROGRESS = frozenset({"Creating", "Updating", "SystemUpdating", "RollingBack"})


class Op:
    """``PlanStep.params["operation"]`` values."""

    CREATE_MODEL = "create_model"
    CREATE_ENDPOINT_CONFIG = "create_endpoint_config"
    CREATE_ENDPOINT = "create_endpoint"
    REGISTER_SCALING = "register_scaling"
    PUT_POLICIES = "put_policies"
    PUT_ALARM = "put_alarm"
    DELETE_SCALING = "delete_scaling"
    UPDATE_ENDPOINT = "update_endpoint"


_SCALING_OPS = frozenset({Op.REGISTER_SCALING, Op.PUT_POLICIES, Op.PUT_ALARM})


# ---------------------------------------------------------------------------
# Instance families (pure)
# ---------------------------------------------------------------------------


def _family(instance_type: str) -> str:
    parts = instance_type.split(".")
    return parts[1] if len(parts) == 3 and parts[0] == "ml" else ""


def accelerator_for(instance_type: str) -> str:
    """The accelerator an instance type carries, as the capability policy names it."""
    family = _family(instance_type)
    if family.startswith("g4ad"):
        return "amd-gpu"
    if family.startswith("inf"):
        return "aws-inferentia"
    if family.startswith("trn"):
        return "aws-trainium"
    if re.match(r"^[gp]\d", family):
        return "nvidia-gpu"
    if re.match(r"^[cmrt]\d", family):
        return "none"
    return "unknown"


def is_graviton(instance_type: str) -> bool:
    """``ml.c6g``, ``ml.m6gd``, ``ml.t4g``…: arm64 hosts that cannot run an amd64 image."""
    return bool(re.match(r"^[cmrt]\d+g[a-z]*$", _family(instance_type)))


# ---------------------------------------------------------------------------
# The driver
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Built:
    names: DeploymentNames
    steps: list[PlanStep]


class SageMakerAsyncDriver(RuntimeDriver):
    driver_id = DRIVER_ID

    def __init__(
        self,
        settings: SageMakerAsyncSettings | None = None,
        *,
        clients: SageMakerClients | None = None,
        registry: Any | None = None,
        driver_registry: DriverRegistry | None = None,
        experimental_drivers: Collection[str] = (),
        enabled_drivers: Collection[str] | None = None,
        routing: RoutingGate | None = None,
        sleep: Callable[[int], None] = time.sleep,
        route_ttl_seconds: int = DEFAULT_ROUTE_TTL_SECONDS,
        endpoint_delete_timeout_seconds: int = DEFAULT_ENDPOINT_WAIT_SECONDS,
        poll_seconds: int = 15,
        measured_latency: LatencyEstimate | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Every collaborator is injectable; ``None`` builds the production one lazily.

        ``registry`` is a ``RuntimeResourceRegistry`` (or anything with its
        ``register_platform``/``deregister_platform``); by default the one over the
        ``models-runtime`` table (``MODELS_RUNTIME_TABLE_NAME``). ``enabled_drivers`` is
        the location record's enabled driver IDs (``Location.enabled_driver_ids()``);
        ``experimental_drivers`` is ``models.runtime.experimental_drivers``.
        """
        self._settings_arg = settings
        self._clients_arg = clients
        self._registry_arg = registry
        self._driver_registry_arg = driver_registry
        self._experimental = tuple(experimental_drivers)
        self._enabled = None if enabled_drivers is None else frozenset(enabled_drivers)
        self._routing: RoutingGate = routing or TableRoutingGate()
        self._sleep = sleep
        self._route_ttl = route_ttl_seconds
        self._delete_timeout = endpoint_delete_timeout_seconds
        self._poll = poll_seconds
        self._measured_latency = measured_latency
        self._environ = environ
        self._clock = clock
        self._cache: dict[str, Any] = {}

    # -- lazily built collaborators ----------------------------------------------

    @property
    def settings(self) -> SageMakerAsyncSettings:
        if "settings" not in self._cache:
            self._cache["settings"] = self._settings_arg or SageMakerAsyncSettings.from_env(
                self._environ
            )
        return self._cache["settings"]

    @property
    def clients(self) -> SageMakerClients:
        if "clients" not in self._cache:
            self._cache["clients"] = self._clients_arg or SageMakerClients(self.settings.region)
        return self._cache["clients"]

    @property
    def resource_registry(self) -> Any:
        if "registry" not in self._cache:
            if self._registry_arg is not None:
                self._cache["registry"] = self._registry_arg
            else:
                import os  # noqa: PLC0415

                table = (self._environ or os.environ).get("MODELS_RUNTIME_TABLE_NAME")
                self._cache["registry"] = RuntimeResourceRegistry(
                    table_name=table, region=self.settings.region
                )
        return self._cache["registry"]

    @property
    def driver_registry(self) -> DriverRegistry:
        if "driver_registry" not in self._cache:
            self._cache["driver_registry"] = self._driver_registry_arg or load_registry()
        return self._cache["driver_registry"]

    @property
    def entry(self) -> DriverEntry:
        return self.driver_registry.resolve(DRIVER_ID, VERSION_RANGE)

    @property
    def invocation(self) -> SageMakerInvocation:
        if "invocation" not in self._cache:
            self._cache["invocation"] = SageMakerInvocation(
                self.clients, driver_id=DRIVER_ID, io_for=self._io_for, routing=self._routing
            )
        return self._cache["invocation"]

    @property
    def cleanup(self) -> SageMakerCleanup:
        if "cleanup" not in self._cache:
            self._cache["cleanup"] = SageMakerCleanup(
                self.clients,
                sleep=self._sleep,
                endpoint_wait_seconds=self._delete_timeout,
                poll_seconds=self._poll,
            )
        return self._cache["cleanup"]

    @property
    def quota_cost(self) -> SageMakerQuotaCost:
        if "quota_cost" not in self._cache:
            self._cache["quota_cost"] = SageMakerQuotaCost(
                self.clients, measured_latency=self._measured_latency
            )
        return self._cache["quota_cost"]

    # -- validate ----------------------------------------------------------------

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        registry, entry = self.driver_registry, self.entry
        if self._enabled is not None and DRIVER_ID not in self._enabled:
            raise DriverError(
                ErrorCode.DRIVER_NOT_ACCEPTED,
                f"{entry.label} is not enabled on location {location.location_id!r}",
            )
        types = config.get("instance_types")
        types = [t for t in types if isinstance(t, str)] if isinstance(types, list) else []
        accelerators = sorted({accelerator_for(t) for t in types})
        declared = set(entry.capabilities.accelerators)
        # The policy checks one accelerator; pass the first undeclared one so any refusal wins.
        first = next((a for a in accelerators if a not in declared), None) or (
            accelerators[0] if accelerators else None
        )
        decision = check_driver_use(
            registry,
            entry,
            config=config,
            image_key=image_key,
            profile=profile,
            environment=location.environment,
            experimental_drivers=self._experimental,
            accelerator=first,
        )
        for accelerator in accelerators:
            if accelerator != first:
                check_capabilities(entry, profile, accelerator=accelerator)
        if image_key.architecture == "amd64" and any(is_graviton(t) for t in types):
            raise DriverError(
                ErrorCode.IMAGE_CONTRACT_MISMATCH,
                f"an amd64 image cannot run on arm64 (Graviton) instance types {types}",
            )
        return decision

    # -- plan ----------------------------------------------------------------------

    def _check_location(self, location: Location) -> None:
        s = self.settings
        want = (s.location_id, s.region, s.resource_prefix, s.environment)
        got = (
            location.location_id,
            location.region,
            location.resource_prefix,
            location.environment,
        )
        if want != got:
            raise DriverError(
                ErrorCode.DRIVER_NOT_ACCEPTED,
                f"this {DRIVER_ID} instance serves {want}, not {got}",
            )

    def _location(self) -> Location:
        s = self.settings
        return Location(
            location_id=s.location_id,
            region=s.region,
            resource_prefix=s.resource_prefix,
            environment=s.environment,
        )

    def _io_for(self, deployment: DeploymentSpec) -> IoPaths:
        s = self.settings
        return io_paths(bucket=s.io_bucket, io_root=s.io_root, model_id=deployment.model_id)

    def _arn(self, kind: str, name: str) -> str:
        s = self.settings
        if kind == "alarm":
            return f"arn:{s.partition}:cloudwatch:{s.region}:{s.account_id}:alarm:{name}"
        return f"arn:{s.partition}:sagemaker:{s.region}:{s.account_id}:{kind}/{name.lower()}"

    def _check_config(self, config: dict[str, Any]) -> None:
        problems = self.driver_registry.validate_config(self.entry, config)
        if problems:
            raise DriverError(ErrorCode.DRIVER_CONFIG_INVALID, "; ".join(problems))

    @staticmethod
    def _pools(config: Mapping[str, Any]) -> list[str]:
        return list(config["instance_types"])

    def _build(self, spec: DeploymentSpec, location: Location) -> _Built:
        """Names and every step's exact request: a pure function of (spec, settings)."""
        self._check_location(location)
        self._check_config(spec.config)
        if not _IMAGE_BY_DIGEST.match(spec.image_uri):
            raise DriverError(
                ErrorCode.IMAGE_UNPINNED, f"{spec.image_uri!r} is not <repo>@sha256:<digest>"
            )
        s, cfg = self.settings, spec.config
        environment = dict(OFFLINE_ENV)
        # What today's serving images read (extensions/images/*/src: AUDIO_MODEL_ID,
        # AUDIO_MODEL_VERSION, SERVING_IMAGE_URI, as SageMakerModel sets them). The
        # image URI is the digest the container was started from, recorded as provenance.
        environment.update(
            {
                "AUDIO_MODEL_ID": spec.model_id,
                "AUDIO_MODEL_VERSION": spec.version,
                "SERVING_IMAGE_URI": spec.image_uri,
            }
        )
        container: dict[str, Any] = {"Image": spec.image_uri}
        if spec.bundle_uri is not None:
            match = _BUNDLE_DIGEST.search(spec.bundle_uri)
            if not match or not spec.bundle_uri.startswith("s3://"):
                raise DriverError(
                    ErrorCode.DRIVER_CONFIG_INVALID,
                    f"bundle {spec.bundle_uri!r} is not a content-addressed s3 bundle root",
                )
            environment[BUNDLE_DIGEST_ENV] = match.group("digest")
            container["ModelDataSource"] = {
                "S3DataSource": {
                    "S3Uri": spec.bundle_uri.rstrip("/") + "/",
                    "S3DataType": "S3Prefix",
                    "CompressionType": "None",
                }
            }
        container["Environment"] = environment
        vpc = {"Subnets": list(s.subnet_ids), "SecurityGroupIds": list(s.security_group_ids)}
        model_hash = content_hash(
            "m",
            {
                "version": spec.version,
                "container": container,
                "role": s.execution_role_arn,
                "vpc": vpc,
            },
        )
        io = self._io_for(spec)
        types = self._pools(cfg)
        variant: dict[str, Any] = {"VariantName": VARIANT_NAME, "InitialInstanceCount": 1}
        if len(types) == 1:
            variant["InstanceType"] = types[0]
        else:
            # Pools in priority order. Open point: a pooled variant
            # stalled in us-east-1, so a profile lists one type until that is decided.
            variant["InstancePools"] = [
                {"InstanceType": t, "Priority": i} for i, t in enumerate(types, start=1)
            ]
        low, high = _PROVISION_TIMEOUT_RANGE
        variant["VariantInstanceProvisionTimeoutInSeconds"] = min(
            max(int(cfg["provision_timeout_seconds"]), low), high
        )
        if cfg.get("volume_size_gb"):
            variant["VolumeSizeInGB"] = int(cfg["volume_size_gb"])
        if cfg.get("inference_ami_version"):
            # The host image's NVIDIA driver must support the serving image's CUDA (vllm-async:
            # CUDA 13 on the 580 driver; ml.g5's default 470 driver cannot start it).
            variant["InferenceAmiVersion"] = str(cfg["inference_ami_version"])
        async_config = {
            "OutputConfig": {
                "S3OutputPath": io.s3_output_path,
                "S3FailurePath": io.s3_failure_path,
                "KmsKeyId": s.kms_key_arn,
                # No NotificationConfig (2026-11-17): completion is read from the
                # output and failure paths, nothing subscribes to the topics, and from the
                # isolated model subnets (no SNS interface endpoint) every publish timed out
                # after the inference had already succeeded.
            },
            "ClientConfig": {
                "MaxConcurrentInvocationsPerInstance": s.max_concurrent_invocations_per_instance
            },
        }
        names0 = deployment_names(
            resource_prefix=location.resource_prefix,
            environment=location.environment,
            display_slug=spec.display_slug,
            installation_id=spec.installation_id,
            source_key=spec.source_key,
            deployment_id=spec.deployment_id,
            model_hash=model_hash,
            config_hash="c",  # placeholder: the config hash covers the model name
        )
        variant["ModelName"] = names0.model
        config_hash = content_hash("c", {"variant": variant, "async": async_config})
        names = deployment_names(
            resource_prefix=location.resource_prefix,
            environment=location.environment,
            display_slug=spec.display_slug,
            installation_id=spec.installation_id,
            source_key=spec.source_key,
            deployment_id=spec.deployment_id,
            model_hash=model_hash,
            config_hash=config_hash,
        )
        tags = s.tag_list()
        model_request = {
            "ModelName": names.model,
            "ExecutionRoleArn": s.execution_role_arn,
            "PrimaryContainer": container,
            "VpcConfig": vpc,
            "Tags": tags,
        }
        config_request = {
            "EndpointConfigName": names.endpoint_config,
            "ProductionVariants": [variant],
            "AsyncInferenceConfig": async_config,
            "Tags": tags,
        }
        endpoint_request = {
            "EndpointName": names.endpoint,
            "EndpointConfigName": names.endpoint_config,
            "Tags": tags,
        }
        steps = [
            PlanStep(
                order=0,
                action="create",
                resource_type=ResourceType.SAGEMAKER_MODEL.value,
                physical_name=names.model,
                registry_type=ResourceType.SAGEMAKER_MODEL.value,
                params={
                    "operation": Op.CREATE_MODEL,
                    "request": model_request,
                    "arn": self._arn("model", names.model),
                },
            ),
            PlanStep(
                order=1,
                action="create",
                resource_type=ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
                physical_name=names.endpoint_config,
                registry_type=ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
                params={
                    "operation": Op.CREATE_ENDPOINT_CONFIG,
                    "request": config_request,
                    "arn": self._arn("endpoint-config", names.endpoint_config),
                    "region": s.region,
                    "instance_types": types,
                },
            ),
            PlanStep(
                order=2,
                action="create",
                resource_type=ResourceType.SAGEMAKER_ENDPOINT.value,
                physical_name=names.endpoint,
                registry_type=ResourceType.SAGEMAKER_ENDPOINT.value,
                params={
                    "operation": Op.CREATE_ENDPOINT,
                    "request": endpoint_request,
                    "arn": self._arn("endpoint", names.endpoint),
                    "provisioning_deadline_seconds": int(cfg["provision_timeout_seconds"])
                    + PROVISION_GRACE_SECONDS,
                },
            ),
            PlanStep(
                order=3,
                action="create",
                resource_type=ResourceType.AUTOSCALING_TARGET.value,
                physical_name=names.scalable_target,
                registry_type=ResourceType.AUTOSCALING_TARGET.value,
                params={
                    "operation": Op.REGISTER_SCALING,
                    "after": "InService",
                    "request": scaling.target_request(
                        names, max_capacity=int(cfg["max_capacity"]), tags=s.tags()
                    ),
                    "extra": target_extra(names.endpoint),
                },
            ),
            PlanStep(
                order=4,
                # Policies are children of the registered target (deregistering it removes
                # them), so this step updates the target rather than creating a row.
                action="update",
                resource_type="autoscaling_policy",
                physical_name=names.scalable_target,
                registry_type=ResourceType.AUTOSCALING_TARGET.value,
                params={
                    "operation": Op.PUT_POLICIES,
                    "after": "InService",
                    "requests": scaling.policy_requests(names),
                },
            ),
        ]
        alarms = scaling.alarm_requests(
            names, idle_minutes=int(cfg["scale_in_idle_minutes"]), tags=tags
        )
        for i, (request, policy) in enumerate(alarms, start=5):
            steps.append(
                PlanStep(
                    order=i,
                    action="create",
                    resource_type=ResourceType.CLOUDWATCH_ALARM.value,
                    physical_name=request["AlarmName"],
                    registry_type=ResourceType.CLOUDWATCH_ALARM.value,
                    params={
                        "operation": Op.PUT_ALARM,
                        "after": "InService",
                        "request": request,
                        "policy": policy,
                        "arn": self._arn("alarm", request["AlarmName"]),
                    },
                )
            )
        return _Built(names=names, steps=steps)

    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan:
        built = self._build(desired, location)
        if isinstance(observed, SageMakerObserved):
            present = set(observed.present)
            steps = [
                s
                for s in built.steps
                if not (
                    (s.action == "create" and s.physical_name in present)
                    or (s.params["operation"] == Op.PUT_POLICIES and observed.policies_present)
                )
            ]
        elif observed.phase == "ready" and desired.version in observed.versions:
            steps = []
        else:
            steps = built.steps
        return Plan(
            deployment_id=desired.deployment_id,
            driver_id=DRIVER_ID,
            driver_version=desired.driver_version,
            steps=steps,
            physical_names=built.names.physical_names(),
            quota_requests=[
                QuotaRequest(service=QUOTA_SERVICE, quota=endpoint_quota_name(t), amount=1)
                for t in self._pools(desired.config)
            ],
        )

    # -- registry ------------------------------------------------------------------

    def _row(self, step: PlanStep, deployment_id: str) -> RegistryRow:
        assert step.registry_type is not None
        return RegistryRow(
            resource_type=step.registry_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
            extra=dict(step.params.get("extra") or {}),
        )

    def _register(self, row: RegistryRow, arn: str = "") -> None:
        """Write the row BEFORE the create call. A failure here aborts the create."""
        s = self.settings
        self.resource_registry.register_platform(
            service=REGISTRY_SERVICE,
            resource_type=row.resource_type,
            physical_id=row.physical_id,
            arn=arn,
            region=s.region,
            account_id=s.account_id,
            parent_entity_id=row.parent_entity_id,
            extra=dict(row.extra),
        )

    def _deregister(self, row: RegistryRow) -> None:
        self.resource_registry.deregister_platform(
            service=REGISTRY_SERVICE, resource_type=row.resource_type, physical_id=row.physical_id
        )

    # -- ownership -----------------------------------------------------------------

    def _require_owned(self, tags: Mapping[str, str], name: str) -> None:
        s = self.settings
        want = {
            TAG_DEPLOYMENT: s.deployment_tag,
            TAG_RESOURCE_OWNER: RESOURCE_OWNER_VALUE,
            TAG_LOCATION: s.location_id,
        }
        if any(tags.get(k) != v for k, v in want.items()):
            raise NamingError(
                ErrorCode.NAME_CONFLICT,
                f"{name} exists but is not owned by this deployment's runtime models "
                f"(tags {dict(tags)}); it is never renamed or adopted (§7.3)",
            )

    def _sagemaker_tags(self, arn: str) -> dict[str, str]:
        resp = self.clients.sagemaker.list_tags(ResourceArn=arn)
        return {t["Key"]: t["Value"] for t in resp.get("Tags", [])}

    def _describe(self, call: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        try:
            return call()
        except Exception as exc:
            if is_not_found(exc):
                return None
            raise

    def _describe_endpoint(self, name: str) -> dict[str, Any] | None:
        return self._describe(lambda: self.clients.sagemaker.describe_endpoint(EndpointName=name))

    # -- provision -------------------------------------------------------------------

    def _run_step(self, deployment_id: str, step: PlanStep) -> tuple[str, RegistryRow | None]:
        """``("created", row)``, ``("present", None)`` or ``("updated", None)``."""
        op = step.params["operation"]
        sm = self.clients.sagemaker
        name = step.physical_name
        request = step.params.get("request", {})
        if op == Op.CREATE_MODEL:
            existing = self._describe(lambda: sm.describe_model(ModelName=name))
            if existing is not None:
                self._require_owned(self._sagemaker_tags(existing["ModelArn"]), name)
                self._require_same_model(existing, request)
                return "present", None
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            sm.create_model(**request)
            return "created", row
        if op == Op.CREATE_ENDPOINT_CONFIG:
            existing = self._describe(lambda: sm.describe_endpoint_config(EndpointConfigName=name))
            if existing is not None:
                self._require_owned(self._sagemaker_tags(existing["EndpointConfigArn"]), name)
                self._require_same_config(existing, request)
                return "present", None
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            sm.create_endpoint_config(**self._fit_pool_to_quota(request))
            return "created", row
        if op == Op.CREATE_ENDPOINT:
            existing = self._describe_endpoint(name)
            if existing is not None:
                self._require_owned(self._sagemaker_tags(existing["EndpointArn"]), name)
                if existing.get("EndpointStatus") != "Failed":
                    return "present", None
                # A Failed endpoint cannot be updated — delete, wait, create.
                sm.delete_endpoint(EndpointName=name)
                self.cleanup.wait_endpoint_gone(name)
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            sm.create_endpoint(**request)
            return "created", row
        names = self._scaling_names(step)
        # A present target, policy or alarm whose settings differ from the request is re-put
        # (the calls are upserts): an upgrade that changes only scaling config, such as
        # scale_in_idle_minutes, must converge rather than keep the old values (found in
        # the release gate). One that matches is left alone, so a no-op pass makes no write.
        if op == Op.REGISTER_SCALING:
            if scaling.target_exists(self.clients, names):
                if not scaling.target_drift(self.clients, names, request):
                    return "present", None
                scaling.register_target(self.clients, request)
                return "updated", None
            row = self._row(step, deployment_id)
            self._register(row)
            scaling.register_target(self.clients, request)
            return "created", row
        if op == Op.PUT_POLICIES:
            for policy in scaling.drifted_policies(self.clients, names, step.params["requests"]):
                scaling.put_policy(self.clients, policy)
            return "updated", None
        if op == Op.PUT_ALARM:
            present = name in scaling.alarms_present(self.clients, [name])
            if present:
                tags = self.clients.cloudwatch.list_tags_for_resource(
                    ResourceARN=step.params["arn"]
                ).get("Tags", [])
                self._require_owned({t["Key"]: t["Value"] for t in tags}, name)
            arn = scaling.policy_arns(self.clients, names).get(step.params["policy"])
            if not arn:
                raise RuntimeError(f"{name}: scaling policy {step.params['policy']} is missing")
            if present:
                if not scaling.alarm_drift(self.clients, request, arn):
                    return "present", None
                scaling.put_alarm(self.clients, request, arn)
                return "updated", None
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            scaling.put_alarm(self.clients, request, arn)
            return "created", row
        raise ValueError(f"unknown step operation {op!r}")

    def _fit_pool_to_quota(self, request: dict[str, Any]) -> dict[str, Any]:
        """The endpoint-config request naming only pool types that have quota headroom.

        SageMaker refuses a whole InstancePools endpoint (ResourceLimitExceeded) when any
        listed type has no headroom, and quota can change between preview and create. Order
        is kept; a pool left with one type becomes a plain ``InstanceType`` variant. Types
        whose quota cannot be read are kept. Raises when no listed type has headroom.
        """
        variant = request["ProductionVariants"][0]
        pools = variant.get("InstancePools")
        if not pools:
            return request
        ordered = [p["InstanceType"] for p in sorted(pools, key=lambda p: p["Priority"])]
        headroom = endpoint_headroom(self.clients.service_quotas, self.clients.sagemaker, ordered)
        usable = usable_pool(ordered, headroom)
        if not usable:
            raise DriverError(
                ErrorCode.QUOTA_EXCEEDED,
                "no instance type in the pool has endpoint quota headroom: "
                + ", ".join(f"{t} ({headroom.get(t)} free)" for t in ordered),
            )
        if usable == ordered:
            return request
        _logger.warning(
            "dropping pool types without quota headroom",
            extra={"dropped": [t for t in ordered if t not in usable], "kept": usable},
        )
        fitted = {k: v for k, v in variant.items() if k != "InstancePools"}
        if len(usable) == 1:
            fitted["InstanceType"] = usable[0]
        else:
            fitted["InstancePools"] = [
                {"InstanceType": t, "Priority": i} for i, t in enumerate(usable, start=1)
            ]
        return {**request, "ProductionVariants": [fitted]}

    @staticmethod
    def _scaling_names(step: PlanStep) -> DeploymentNames:
        """The names a scaling step addresses (its target is the endpoint's variant)."""
        if step.params["operation"] == Op.PUT_ALARM:
            endpoint = step.params["request"]["Dimensions"][0]["Value"]
        elif step.params["operation"] == Op.PUT_POLICIES:
            endpoint = step.params["requests"][0]["ResourceId"].split("/")[1]
        else:
            endpoint = step.params["request"]["ResourceId"].split("/")[1]
        return DeploymentNames(
            endpoint=endpoint,
            model="",
            endpoint_config="",
            scalable_target=step.physical_name,
            backlog_policy="",
            wake_policy="",
            idle_policy="",
            wake_alarm="",
            idle_alarm="",
        )

    @staticmethod
    def _require_same_model(existing: Mapping[str, Any], request: Mapping[str, Any]) -> None:
        got = existing.get("PrimaryContainer", {})
        want = request["PrimaryContainer"]
        same = (
            got.get("Image") == want["Image"]
            and (got.get("Environment") or {}) == want["Environment"]
            and existing.get("ExecutionRoleArn") == request["ExecutionRoleArn"]
        )
        if not same:
            raise NamingError(
                ErrorCode.NAME_CONFLICT,
                f"model {request['ModelName']} exists with different content (hash collision)",
            )

    @staticmethod
    def _require_same_config(existing: Mapping[str, Any], request: Mapping[str, Any]) -> None:
        got = [v.get("ModelName") for v in existing.get("ProductionVariants", [])]
        want = [v["ModelName"] for v in request["ProductionVariants"]]
        if got != want:
            raise NamingError(
                ErrorCode.NAME_CONFLICT,
                f"endpoint config {request['EndpointConfigName']} names models {got}, not {want}",
            )

    def provision(self, plan: Plan) -> SageMakerProvisionResult:
        created: list[str] = []
        present: list[str] = []
        registered: list[RegistryRow] = []
        deferred: list[str] = []
        deadline: int | None = None
        in_service: bool | None = None
        endpoint = plan.physical_names[PhysicalName.ENDPOINT]
        for step in sorted(plan.steps, key=lambda s: s.order):
            op = step.params["operation"]
            if op == Op.CREATE_ENDPOINT:
                deadline = int(step.params["provisioning_deadline_seconds"])
                in_service = None  # re-read after the endpoint step
            if op in _SCALING_OPS:
                if in_service is None:
                    described = self._describe_endpoint(endpoint)
                    in_service = bool(described and described["EndpointStatus"] == "InService")
                if not in_service:
                    if step.physical_name not in deferred:
                        deferred.append(step.physical_name)
                    continue
            outcome, row = self._run_step(plan.deployment_id, step)
            if step.action != "create":
                continue
            if outcome == "created" and row is not None:
                created.append(step.physical_name)
                registered.append(row)
            else:
                present.append(step.physical_name)
        return SageMakerProvisionResult(
            created=created,
            already_present=present,
            registered=registered,
            deferred=deferred,
            provisioning_deadline_seconds=deadline,
        )

    # -- observe / descriptor / probe ------------------------------------------------

    def observe(self, deployment: DeploymentRecord) -> SageMakerObserved:
        names = DeploymentNames.from_physical_names(deployment.physical_names)
        sm = self.clients.sagemaker
        endpoint = self._describe_endpoint(names.endpoint)
        present: list[str] = []
        if self._describe(lambda: sm.describe_model(ModelName=names.model)) is not None:
            present.append(names.model)
        if (
            self._describe(
                lambda: sm.describe_endpoint_config(EndpointConfigName=names.endpoint_config)
            )
            is not None
        ):
            present.append(names.endpoint_config)
        status = endpoint["EndpointStatus"] if endpoint else None
        if endpoint is not None and status != "Failed":
            present.append(names.endpoint)
        if scaling.target_exists(self.clients, names):
            present.append(names.scalable_target)
        policies_present = set(names.policies) <= scaling.policies_present(self.clients, names)
        present += sorted(scaling.alarms_present(self.clients, names.alarms))
        if endpoint is None:
            return SageMakerObserved(
                phase="absent", present=present, policies_present=policies_present
            )
        phase = phase_for_status(status)
        reason, kind, stalled = None, None, False
        if status == "Creating":
            launch, reason = self._launch_state(deployment, endpoint)
            if launch == "stalled":
                phase, kind, stalled = "failed", "waiting_for_capacity", True
        if phase == "failed" and not stalled:
            failure = classify_failure(endpoint.get("FailureReason"))
            kind = failure.kind
            reason = f"{failure.kind}: {failure.reason}"
        elif phase == "ready" and self._routing.is_stopped(deployment):
            phase = "draining"
        config_name = endpoint.get("EndpointConfigName")
        versions = [deployment.version] if config_name == names.endpoint_config else []
        capacity = None
        variants = endpoint.get("ProductionVariants") or []
        if variants:
            v = variants[0]
            capacity = Capacity(
                desired=int(v.get("DesiredInstanceCount") or 0),
                current=int(v.get("CurrentInstanceCount") or 0),
            )
        return SageMakerObserved(
            phase=phase,  # type: ignore[arg-type]
            reason=reason,
            versions=versions,
            capacity=capacity,
            endpoint_status=status,
            endpoint_config_name=config_name,
            failure_kind=kind,
            capacity_stall=stalled,
            present=present,
            policies_present=policies_present,
        )

    def _instance_started(self, endpoint: Mapping[str, Any]) -> bool:
        """Whether SageMaker has launched an instance for a ``Creating`` endpoint.

        True with a ``CurrentInstanceCount`` or, once an instance runs, a log stream in
        ``/aws/sagemaker/Endpoints/<name>``. Anything this cannot read (no permission, a
        throttle) counts as started: a stall is only declared on positive evidence.
        """
        for v in endpoint.get("ProductionVariants") or []:
            if int(v.get("CurrentInstanceCount") or 0) > 0:
                return True
        group = f"/aws/sagemaker/Endpoints/{endpoint['EndpointName']}"
        try:
            found = self.clients.logs.describe_log_streams(logGroupName=group, limit=1)
        except ClientError as exc:
            return not is_not_found(exc)
        except Exception:  # noqa: BLE001 — unknown is not a stall
            return True
        return bool(found.get("logStreams"))

    def _launch_state(
        self, deployment: DeploymentRecord, endpoint: Mapping[str, Any]
    ) -> tuple[str, str | None]:
        """The launch state of a ``Creating`` endpoint and the reason to show for it."""
        created = endpoint.get("CreationTime")
        if not isinstance(created, datetime):
            return "started", None
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        age = (self._clock() - created).total_seconds()
        deadline = int(
            deployment.config.get(
                "capacity_launch_deadline_seconds", DEFAULT_LAUNCH_DEADLINE_SECONDS
            )
        )
        # Ask CloudWatch only once the answer can matter.
        cheap = launch_state(age_seconds=age, deadline_seconds=deadline, instance_started=False)
        if cheap == "launching":
            return "launching", None
        if self._instance_started(endpoint):
            return "started", None
        types = ", ".join(self._pools(deployment.config))
        if cheap == "stalled":
            minutes = max(int(age // 60), 1)
            return (
                "stalled",
                f"waiting_for_capacity: no GPU capacity for {types} after {minutes} min "
                "(SageMaker started no instance)",
            )
        since = created.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        return "waiting", f"waiting for a machine since {since}, trying {types}"

    def _billing(self, deployment: DeploymentRecord, s: Any) -> dict[str, str]:
        pools = self._pools(deployment.config)
        billing = {
            "basis": "instance_hour",
            "instanceType": pools[0],
            "region": s.region,
            "accountId": s.account_id,
        }
        if len(pools) > 1:
            # The ordered list, so readers know a pool is in play and resolve the type
            # that served: the first listed is only the one SageMaker tries first.
            billing["instanceTypes"] = ",".join(pools)
            # Each type's hardware, so a reader matches the hardware a serving container
            # reports (result.json `hardware`) to the type that actually ran the job.
            from ...hub_package import INSTANCES  # noqa: PLC0415

            facts = {
                t: {
                    "gpuCount": INSTANCES[t].host_gpus or INSTANCES[t].gpu_count,
                    "vramBytes": INSTANCES[t].vram_bytes,
                    "hostMemoryBytes": INSTANCES[t].host_memory_bytes,
                }
                for t in pools
                if t in INSTANCES
            }
            if facts:
                billing["instancePoolFacts"] = json.dumps(facts, separators=(",", ":"))
        return billing

    def build_descriptor(
        self, deployment: DeploymentRecord, observed: Observed
    ) -> TargetDescriptor:
        s = self.settings
        return TargetDescriptor(
            deployment_id=deployment.deployment_id,
            location_id=deployment.location_id,
            driver_id=DRIVER_ID,
            driver_version=deployment.driver_version,
            profile=deployment.profile_class,
            version=observed.versions[0] if observed.versions else deployment.version,
            mode="async",
            image_key=deployment.image_key,
            endpoint_name=deployment.physical_names[PhysicalName.ENDPOINT],
            function_alias_arn=None,
            gateway=None,
            io=self._io_for(deployment).descriptor(),
            invocation_timeout_seconds=int(deployment.config["invocation_timeout_seconds"]),
            billing=self._billing(deployment, s),
        )

    def probe(self, deployment: DeploymentRecord) -> ProbeResult:
        endpoint = self._describe_endpoint(deployment.physical_names[PhysicalName.ENDPOINT])
        if endpoint is None:
            return ProbeResult(health="absent", reason="endpoint not found")
        status = endpoint["EndpointStatus"]
        phase = phase_for_status(status)
        if phase == "ready":
            if self._routing.is_stopped(deployment):
                return ProbeResult(health="degraded", reason="routes stopped (draining)")
            return ProbeResult(health="healthy")
        if phase in ("provisioning", "updating"):
            return ProbeResult(health="degraded", reason=status)
        return ProbeResult(
            health="unhealthy", reason=f"{status}: {endpoint.get('FailureReason') or ''}".strip()
        )

    # -- upgrade ----------------------------------------------------------------

    def _model_config_rows(self, deployment_id: str, names: DeploymentNames) -> list[RegistryRow]:
        return [
            RegistryRow(
                resource_type=ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
                physical_id=names.endpoint_config,
                parent_entity_id=deployment_id,
            ),
            RegistryRow(
                resource_type=ResourceType.SAGEMAKER_MODEL.value,
                physical_id=names.model,
                parent_entity_id=deployment_id,
            ),
        ]

    def _scaling_rows(self, deployment_id: str, names: DeploymentNames) -> list[RegistryRow]:
        alarms = [
            RegistryRow(
                resource_type=ResourceType.CLOUDWATCH_ALARM.value,
                physical_id=a,
                parent_entity_id=deployment_id,
            )
            for a in names.alarms
        ]
        target = RegistryRow(
            resource_type=ResourceType.AUTOSCALING_TARGET.value,
            physical_id=names.scalable_target,
            parent_entity_id=deployment_id,
            extra=target_extra(names.endpoint),
        )
        return [*alarms, target]

    def _upgrade_plan(
        self,
        deployment: DeploymentRecord,
        to_version: DeploymentSpec,
        built: _Built,
        type_change: bool,
    ) -> Plan:
        old = DeploymentNames.from_physical_names(deployment.physical_names)
        steps = [s.model_copy(update={"order": i}) for i, s in enumerate(built.steps[:2])]
        if type_change:
            for row in self._scaling_rows(deployment.deployment_id, old):
                steps.append(
                    PlanStep(
                        order=len(steps),
                        action="delete",
                        resource_type=row.resource_type,
                        physical_name=row.physical_id,
                        registry_type=row.resource_type,
                        params={"operation": Op.DELETE_SCALING},
                    )
                )
        steps.append(
            PlanStep(
                order=len(steps),
                action="update",
                resource_type=ResourceType.SAGEMAKER_ENDPOINT.value,
                physical_name=old.endpoint,
                registry_type=ResourceType.SAGEMAKER_ENDPOINT.value,
                params={
                    "operation": Op.UPDATE_ENDPOINT,
                    "request": {
                        "EndpointName": old.endpoint,
                        "EndpointConfigName": built.names.endpoint_config,
                        # Keep the current instance count unless the type or pools change.
                        "RetainAllVariantProperties": not type_change,
                    },
                },
            )
        )
        return Plan(
            deployment_id=deployment.deployment_id,
            driver_id=DRIVER_ID,
            driver_version=to_version.driver_version,
            steps=steps,
            physical_names=built.names.physical_names(),
            quota_requests=[
                QuotaRequest(service=QUOTA_SERVICE, quota=endpoint_quota_name(t), amount=1)
                for t in self._pools(to_version.config)
            ],
        )

    def _result(
        self,
        plan: Plan,
        state: UpgradeState,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        deferred: list[RegistryRow] | None = None,
        preserved: bool = True,
    ) -> SageMakerUpgradeResult:
        return SageMakerUpgradeResult(
            plan=plan,
            succeeded=state == "applied",
            previous_version_preserved=preserved and state != "applied",
            state=state,
            reason=reason,
            error_code=error_code,
            deferred_cleanup=deferred or [],
        )

    def _teardown_scaling(self, deployment_id: str, names: DeploymentNames) -> None:
        """Alarms, policies and the target: AWS rejects an instance-type update otherwise."""
        for row in self._scaling_rows(deployment_id, names):
            self.cleanup.delete(row)
            if not self.cleanup.exists(row):
                self._deregister(row)

    def _ensure_scaling(self, deployment_id: str, built: _Built) -> None:
        for step in built.steps:
            if step.params["operation"] in _SCALING_OPS:
                self._run_step(deployment_id, step)

    def upgrade(
        self, deployment: DeploymentRecord, to_version: DeploymentSpec
    ) -> SageMakerUpgradeResult:
        """Start (or resume) the upgrade: new model and config, then ``UpdateEndpoint``.

        Returns ``pending`` once the update is requested; :meth:`upgrade_outcome`
        reports ``applied`` or ``rolled_back`` when the endpoint is ``InService`` again.
        A failure before ``UpdateEndpoint`` leaves the endpoint on its old config.
        """
        built = self._build(to_version, self._location())
        type_change = self._pools(deployment.config) != self._pools(to_version.config)
        plan = self._upgrade_plan(deployment, to_version, built, type_change)
        old = DeploymentNames.from_physical_names(deployment.physical_names)
        endpoint = self._describe_endpoint(old.endpoint)
        if endpoint is None:
            return self._result(plan, "failed", reason="endpoint not found", preserved=False)
        if endpoint.get("EndpointConfigName") == built.names.endpoint_config:
            return self.upgrade_outcome(deployment, to_version)
        if endpoint["EndpointStatus"] != "InService":
            return self._result(plan, "pending", reason=f"endpoint is {endpoint['EndpointStatus']}")
        created: list[RegistryRow] = []
        for step in built.steps[:2]:
            try:
                outcome, row = self._run_step(deployment.deployment_id, step)
            except (ClientError, RuntimeModelError) as exc:
                failed_row = self._row(step, deployment.deployment_id)
                if not self.cleanup.exists(failed_row):
                    self._deregister(failed_row)
                return self._result(
                    plan, "failed", reason=f"{step.params['operation']}: {exc}", deferred=created
                )
            if outcome == "created" and row is not None:
                created.append(row)
        try:
            if type_change:
                self._teardown_scaling(deployment.deployment_id, old)
            self.clients.sagemaker.update_endpoint(**plan.steps[-1].params["request"])
        except ClientError as exc:
            if type_change:
                self._ensure_scaling(
                    deployment.deployment_id, self._build(deployment, self._location())
                )
            return self._result(
                plan,
                "failed",
                reason=f"update_endpoint: {exc}",
                deferred=self._new_rows(deployment, built),
            )
        return self._result(plan, "pending", reason="UpdateEndpoint requested")

    def _new_rows(self, deployment: DeploymentRecord, built: _Built) -> list[RegistryRow]:
        old = DeploymentNames.from_physical_names(deployment.physical_names)
        keep = {old.model, old.endpoint_config}
        return [
            r
            for r in self._model_config_rows(deployment.deployment_id, built.names)
            if r.physical_id not in keep
        ]

    def upgrade_outcome(
        self, deployment: DeploymentRecord, to_version: DeploymentSpec
    ) -> SageMakerUpgradeResult:
        """On ``InService``, compare ``EndpointConfigName`` with the new config."""
        built = self._build(to_version, self._location())
        type_change = self._pools(deployment.config) != self._pools(to_version.config)
        plan = self._upgrade_plan(deployment, to_version, built, type_change)
        old = DeploymentNames.from_physical_names(deployment.physical_names)
        endpoint = self._describe_endpoint(old.endpoint)
        if endpoint is None:
            return self._result(plan, "failed", reason="endpoint not found", preserved=False)
        status = endpoint["EndpointStatus"]
        if status in _IN_PROGRESS:
            return self._result(plan, "pending", reason=f"endpoint is {status}")
        new_rows = self._new_rows(deployment, built)
        if (
            status == "InService"
            and endpoint.get("EndpointConfigName") == built.names.endpoint_config
        ):
            self._ensure_scaling(deployment.deployment_id, built)
            old_rows = [
                r
                for r in self._model_config_rows(deployment.deployment_id, old)
                if r.physical_id not in {built.names.model, built.names.endpoint_config}
            ]
            return self._result(plan, "applied", deferred=old_rows)
        if status == "InService":
            # SageMaker rolled back: restore scaling for the version still serving.
            self._ensure_scaling(
                deployment.deployment_id, self._build(deployment, self._location())
            )
            return self._result(
                plan,
                "rolled_back",
                error_code=ErrorCode.UPGRADE_ROLLED_BACK.value,
                reason=f"endpoint serves {endpoint.get('EndpointConfigName')}",
                deferred=new_rows,
            )
        # FAILED during update is handled as a rollback; the endpoint keeps
        # serving the old config, and scaling is restored once it is InService again.
        return self._result(
            plan,
            "failed",
            error_code=ErrorCode.UPGRADE_ROLLED_BACK.value,
            reason=f"{status}: {endpoint.get('FailureReason') or ''}".strip(),
            deferred=new_rows,
        )

    # -- drain / delete ----------------------------------------------------------------

    def drain(self, deployment: DeploymentRecord) -> SageMakerDrainResult:
        """Stop new routes (the table's job, via the gate), wait the routing TTL.

        No platform call. The in-flight bound — queued and running async requests, up
        to ``invocation_timeout_seconds`` — is returned for the worker's ``draining``
        deadline rather than slept here.
        """
        self._routing.stop(deployment)
        self._sleep(self._route_ttl)
        in_flight = int(deployment.config["invocation_timeout_seconds"])
        return SageMakerDrainResult(
            drained=True,
            waited_seconds=self._route_ttl,
            in_flight_bound_seconds=in_flight,
            drain_bound_seconds=self._route_ttl + in_flight,
        )

    def in_flight_idle(self, deployment: DeploymentRecord) -> bool:
        """True when no async request is queued or running on the endpoint.

        Read after :meth:`drain` has stopped routing and waited the routing TTL, so nothing new
        can arrive. ``ApproximateBacklogSize`` counts the requests queued and those being
        processed; it must read zero over the last ``IDLE_LOOKBACK_MINUTES``. Anything
        unreadable is "not idle": the worker then waits out the full in-flight bound. No datapoint
        at all (an endpoint scaled to zero publishes none) counts as idle.
        """
        endpoint = (deployment.physical_names or {}).get(PhysicalName.ENDPOINT)
        if not endpoint:
            return True  # never created
        try:
            described = self._describe_endpoint(endpoint)
            # Gone or Failed: nothing is serving, so nothing is in flight.
            if described is None or described.get("EndpointStatus") == "Failed":
                return True
            end = datetime.now(UTC)
            resp = self.clients.cloudwatch.get_metric_statistics(
                Namespace="AWS/SageMaker",
                MetricName="ApproximateBacklogSize",
                Dimensions=[{"Name": "EndpointName", "Value": endpoint}],
                StartTime=end - timedelta(minutes=IDLE_LOOKBACK_MINUTES),
                EndTime=end,
                Period=60,
                Statistics=["Maximum"],
            )
        except Exception as exc:  # noqa: BLE001 — unknown is not idle
            _logger.warning("backlog unreadable", extra={"endpoint": endpoint, "error": repr(exc)})
            return False
        return all(float(p.get("Maximum") or 0) == 0 for p in resp.get("Datapoints", []))

    def _deployment_rows(self, deployment: DeploymentRecord) -> list[RegistryRow]:
        """Every row this Deployment can hold: the recorded names plus what the endpoint uses."""
        did = deployment.deployment_id
        names = DeploymentNames.from_physical_names(deployment.physical_names)
        rows = [
            *self._scaling_rows(did, names),
            RegistryRow(
                resource_type=ResourceType.SAGEMAKER_ENDPOINT.value,
                physical_id=names.endpoint,
                parent_entity_id=did,
            ),
            *self._model_config_rows(did, names),
        ]
        endpoint = self._describe_endpoint(names.endpoint)
        config = endpoint.get("EndpointConfigName") if endpoint else None
        if config and config != names.endpoint_config:
            rows.append(
                RegistryRow(
                    resource_type=ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
                    physical_id=config,
                    parent_entity_id=did,
                )
            )
            described = self._describe(
                lambda: self.clients.sagemaker.describe_endpoint_config(EndpointConfigName=config)
            )
            for variant in (described or {}).get("ProductionVariants", []):
                if variant.get("ModelName") and variant["ModelName"] != names.model:
                    rows.append(
                        RegistryRow(
                            resource_type=ResourceType.SAGEMAKER_MODEL.value,
                            physical_id=variant["ModelName"],
                            parent_entity_id=did,
                        )
                    )
        return rows

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        if not deployment.physical_names:
            # Names are written before anything is created: with none, nothing exists.
            return DeleteResult(deleted=[], remaining_registry_rows=[])
        rows = self._deployment_rows(deployment)
        deleted: list[str] = []
        remaining: list[RegistryRow] = []
        endpoint_left = False
        downstream = {
            ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
            ResourceType.SAGEMAKER_MODEL.value,
        }
        for resource_type in CLEANUP_ORDER:
            for row in (r for r in rows if r.resource_type == resource_type):
                if endpoint_left and resource_type in downstream:
                    # Never remove what a still-present endpoint uses.
                    remaining.append(row)
                    continue
                try:
                    gone = self._delete_if_present(row)
                except Exception as exc:  # noqa: BLE001 — any failure leaves the row: cleanup_pending
                    _log_cleanup_failure(row, exc)
                    gone = False
                if gone:
                    self._deregister(row)
                    deleted.append(row.physical_id)
                else:
                    remaining.append(row)
                    endpoint_left = endpoint_left or (
                        resource_type == ResourceType.SAGEMAKER_ENDPOINT.value
                    )
        return DeleteResult(deleted=deleted, remaining_registry_rows=remaining)

    def _delete_if_present(self, row: RegistryRow) -> bool:
        """Delete ``row`` unless it is already absent; True once it is verified gone.

        Probing first is not an optimisation: the worker's SageMaker delete permissions
        are conditioned on this deployment's resource tags, and a resource that was
        never created has none, so deleting it is ``AccessDenied``, not "not found"
        (found live in the release gate after a failed CreateEndpointConfig).
        """
        if not self.cleanup.exists(row):
            return True
        self.cleanup.delete(row)
        return not self.cleanup.exists(row)

    def delete_rows(self, rows: Sequence[RegistryRow]) -> list[RegistryRow]:
        """Delete the given rows in cleanup order; deregister each one verified gone.

        Used for an upgrade's deferred cleanup: the old model and endpoint
        config after the drain window, or the abandoned new ones after a rollback.
        """
        order = {t: i for i, t in enumerate(CLEANUP_ORDER)}
        remaining: list[RegistryRow] = []
        for row in sorted(rows, key=lambda r: order.get(r.resource_type, len(order))):
            try:
                gone = self._delete_if_present(row)
            except Exception as exc:  # noqa: BLE001 — any failure leaves the row for a retry
                _log_cleanup_failure(row, exc)
                gone = False
            if gone:
                self._deregister(row)
            else:
                remaining.append(row)
        return remaining


def _log_cleanup_failure(row: RegistryRow, exc: Exception) -> None:
    """A swallowed cleanup failure leaves the row (cleanup_pending); say why, or nobody can."""
    _logger.warning(
        "sagemaker-async cleanup failed",
        extra={
            "resource_type": row.resource_type,
            "physical_id": row.physical_id,
            "error": repr(exc)[:500],
        },
    )
