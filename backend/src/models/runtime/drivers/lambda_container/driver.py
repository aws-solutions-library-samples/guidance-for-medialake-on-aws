"""The ``lambda-container`` runtime driver.

One instance serves one location (:class:`LambdaContainerSettings`). The deploy worker
owns locks, deadlines and status transitions; this driver owns every platform call:

* ``validate`` — acceptance and environment, the location's enabled drivers, the config
  schema, the ``imageKey`` contract and architecture, the capability policy. No side
  effects and no settings, so the API can call it.
* ``plan`` — five deterministic steps: ``create_log_group`` (the function's own log
  group, with the deployment's retention and tags), ``create_function``
  (``PackageType=Image``, the image architecture, package memory, timeout and ephemeral
  storage, the shared execution role, the isolated model subnets and security group,
  ``LoggingConfig`` naming that log group, ownership tags) and, once the function is
  ``Active``, ``publish_version``, ``set_alias`` (``live``) and, when the config reserves
  concurrency, ``put_concurrency``.
* ``provision`` — Describe before every Create; a resource that exists with this
  deployment's ownership tags is reused, anything else holding the name is
  ``NAME_CONFLICT``. Every registry row is written (``register_platform``,
  ``service="models"``) BEFORE its create call. It waits up to
  ``activation_wait_seconds`` for ``Active`` and defers the alias steps past that.
* ``observe`` / ``probe`` — ``GetFunction`` and ``GetAlias live``.
* ``upgrade`` — ``UpdateFunctionCode`` and ``UpdateFunctionConfiguration`` on
  ``$LATEST``, ``PublishVersion``, then ``UpdateAlias live``. The alias moves last, so a
  failure before it leaves the previous version serving.
* ``drain`` — no platform call; stops routes through the :class:`RoutingGate`, waits the
  routing TTL and returns the in-flight bound (the function timeout).
* ``delete`` — the function, then its log group, each verified gone.

Every control-plane call retries ``TooManyRequestsException`` with backoff
(:func:`.clients.call_with_retry`): Lambda allows 15 control requests per second for the
whole account, shared with the pipeline provisioner.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

from ...capability_policy import PolicyDecision, ProfileClass
from ...driver_registry import DriverEntry, DriverRegistry, load_registry
from ...errors import DriverError, ErrorCode, NamingError, RuntimeModelError
from ..base import (
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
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
from ..sagemaker_async.invocation import RoutingGate, TableRoutingGate
from ..sagemaker_async.settings import (
    RESOURCE_OWNER_VALUE,
    TAG_DEPLOYMENT,
    TAG_LOCATION,
    TAG_RESOURCE_OWNER,
)
from .cleanup import CLEANUP_ORDER, LambdaCleanup, describe_log_group
from .clients import CONFLICT_CODES, THROTTLE_CODES, LambdaClients, call_with_retry, is_not_found
from .invocation import LambdaInvocation
from .names import (
    ALIAS,
    FunctionNames,
    PhysicalName,
    content_hash,
    function_names,
    version_description,
    version_of_description,
)
from .quota_cost import QUOTA_NAME, QUOTA_SERVICE, LambdaQuotaCost
from .results import (
    LambdaDrainResult,
    LambdaObserved,
    LambdaProvisionResult,
    LambdaUpgradeResult,
    UpgradeState,
)
from .settings import LambdaContainerSettings

_logger = Logger(service="modelctl-deploy-model", child=True)

__all__ = [
    "ARCHITECTURES",
    "BUNDLE_DIGEST_ENV",
    "BUNDLE_URI_ENV",
    "DRIVER_ID",
    "MODEL_CONTRACT_ENV",
    "LambdaContainerDriver",
    "Op",
]

DRIVER_ID = "lambda-container"
VERSION_RANGE = ">=1.0.0 <2.0.0"
REGISTRY_SERVICE = "models"
DEFAULT_ROUTE_TTL_SECONDS = 60
#: How long the worker waits on the reconcile pass before a still-``Pending`` function
#: fails the install. Image functions in a VPC are usually Active in 1-3 minutes.
PROVISIONING_DEADLINE_SECONDS = 900
#: ImageKey architecture → Lambda ``Architectures`` value.
ARCHITECTURES = {"amd64": "x86_64", "arm64": "arm64"}

OFFLINE_ENV: dict[str, str] = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
}
#: The startup trust anchor and where the bundle is read from at start.
BUNDLE_DIGEST_ENV = "MEDIALAKE_BUNDLE_DIGEST"
BUNDLE_URI_ENV = "MEDIALAKE_BUNDLE_URI"
#: ``spec.embedding`` of an embedding package (the ONNX graph's names, shape and dimension).
MODEL_CONTRACT_ENV = "MEDIALAKE_MODEL_CONTRACT"

_BUNDLE_DIGEST = re.compile(r"/bundles/sha256/(?P<digest>[0-9a-f]{64})/?$")
_IMAGE_BY_DIGEST = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


class Op:
    """``PlanStep.params["operation"]`` values."""

    CREATE_LOG_GROUP = "create_log_group"
    CREATE_FUNCTION = "create_function"
    PUBLISH_VERSION = "publish_version"
    SET_ALIAS = "set_alias"
    PUT_CONCURRENCY = "put_concurrency"


#: Steps that need an ``Active`` function.
_AFTER_ACTIVE = frozenset({Op.PUBLISH_VERSION, Op.SET_ALIAS, Op.PUT_CONCURRENCY})


@dataclass(frozen=True)
class _Built:
    names: FunctionNames
    description: str
    function_config: dict[str, Any]
    image_uri: str
    architecture: str
    steps: list[PlanStep]


class LambdaContainerDriver(RuntimeDriver):
    driver_id = DRIVER_ID

    def __init__(
        self,
        settings: LambdaContainerSettings | None = None,
        *,
        clients: LambdaClients | None = None,
        registry: Any | None = None,
        driver_registry: DriverRegistry | None = None,
        experimental_drivers: Collection[str] = (),
        enabled_drivers: Collection[str] | None = None,
        routing: RoutingGate | None = None,
        sleep: Callable[[int], None] = time.sleep,
        route_ttl_seconds: int = DEFAULT_ROUTE_TTL_SECONDS,
        activation_wait_seconds: int = 150,
        poll_seconds: int = 5,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        """Every collaborator is injectable; ``None`` builds the production one lazily."""
        self._settings_arg = settings
        self._clients_arg = clients
        self._registry_arg = registry
        self._driver_registry_arg = driver_registry
        self._experimental = tuple(experimental_drivers)
        self._enabled = None if enabled_drivers is None else frozenset(enabled_drivers)
        self._routing: RoutingGate = routing or TableRoutingGate()
        self._sleep = sleep
        self._route_ttl = route_ttl_seconds
        self._activation_wait = activation_wait_seconds
        self._poll = poll_seconds
        self._environ = environ
        self._cache: dict[str, Any] = {}

    # -- lazily built collaborators ----------------------------------------------

    @property
    def settings(self) -> LambdaContainerSettings:
        if "settings" not in self._cache:
            self._cache["settings"] = self._settings_arg or LambdaContainerSettings.from_env(
                self._environ
            )
        return self._cache["settings"]

    @property
    def clients(self) -> LambdaClients:
        if "clients" not in self._cache:
            self._cache["clients"] = self._clients_arg or LambdaClients(self.settings.region)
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
    def invocation(self) -> LambdaInvocation:
        if "invocation" not in self._cache:
            self._cache["invocation"] = LambdaInvocation(
                self.clients, driver_id=DRIVER_ID, routing=self._routing
            )
        return self._cache["invocation"]

    @property
    def cleanup(self) -> LambdaCleanup:
        if "cleanup" not in self._cache:
            self._cache["cleanup"] = LambdaCleanup(self.clients, sleep=self._sleep)
        return self._cache["cleanup"]

    @property
    def quota_cost(self) -> LambdaQuotaCost:
        if "quota_cost" not in self._cache:
            self._cache["quota_cost"] = LambdaQuotaCost(self.clients, sleep=self._sleep)
        return self._cache["quota_cost"]

    def _call(self, fn: Callable[..., Any], *, conflict: bool = False, **kwargs: Any) -> Any:
        codes = THROTTLE_CODES | CONFLICT_CODES if conflict else THROTTLE_CODES
        return call_with_retry(fn, sleep=self._sleep, retry_codes=codes, **kwargs)

    # -- validate ----------------------------------------------------------------

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        entry = self.entry
        if self._enabled is not None and DRIVER_ID not in self._enabled:
            raise DriverError(
                ErrorCode.DRIVER_NOT_ACCEPTED,
                f"{entry.label} is not enabled on location {location.location_id!r}",
            )
        decision = check_driver_use(
            self.driver_registry,
            entry,
            config=config,
            image_key=image_key,
            profile=profile,
            environment=location.environment,
            experimental_drivers=self._experimental,
            accelerator="none",
        )
        arch = config.get("architecture")
        if arch is not None and arch != image_key.architecture:
            raise DriverError(
                ErrorCode.IMAGE_CONTRACT_MISMATCH,
                f"config architecture {arch} does not match the {image_key.architecture} image",
            )
        ceiling = (entry.capabilities.storage or {}).get("memoryMB")
        if ceiling and int(config.get("memory_mb", 0)) > int(ceiling):
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID, f"memory_mb exceeds the driver's {ceiling} MB"
            )
        return decision

    # -- plan ----------------------------------------------------------------------

    def _location(self) -> Location:
        s = self.settings
        return Location(
            location_id=s.location_id,
            region=s.region,
            resource_prefix=s.resource_prefix,
            environment=s.environment,
        )

    def _check_config(self, config: dict[str, Any]) -> None:
        problems = self.driver_registry.validate_config(self.entry, config)
        if problems:
            raise DriverError(ErrorCode.DRIVER_CONFIG_INVALID, "; ".join(problems))

    def _environment(self, spec: DeploymentSpec) -> dict[str, str]:
        env = dict(OFFLINE_ENV)
        # The names today's serving images read (extensions/images/*/src), the same ones
        # the sagemaker-async driver sets; the image URI is recorded as provenance.
        env.update(
            {
                "AUDIO_MODEL_ID": spec.model_id,
                "AUDIO_MODEL_VERSION": spec.version,
                "SERVING_IMAGE_URI": spec.image_uri,
            }
        )
        if spec.bundle_uri is not None:
            match = _BUNDLE_DIGEST.search(spec.bundle_uri)
            if not match or not spec.bundle_uri.startswith("s3://"):
                raise DriverError(
                    ErrorCode.DRIVER_CONFIG_INVALID,
                    f"bundle {spec.bundle_uri!r} is not a content-addressed s3 bundle root",
                )
            env[BUNDLE_DIGEST_ENV] = match.group("digest")
            env[BUNDLE_URI_ENV] = spec.bundle_uri.rstrip("/") + "/"
        if spec.max_input_seconds is not None:
            # The package's duration cap: the runner refuses a longer job with a number
            # instead of being killed at the Lambda timeout.
            env["AUDIO_MAX_INPUT_SECONDS"] = str(int(spec.max_input_seconds))
        if spec.model_contract is not None:
            # The package's reviewed graph contract (spec.embedding), canonical JSON.
            env[MODEL_CONTRACT_ENV] = json.dumps(
                spec.model_contract, sort_keys=True, separators=(",", ":")
            )
        return env

    def _build(self, spec: DeploymentSpec, location: Location) -> _Built:
        if spec.driver_id != DRIVER_ID:
            raise DriverError(ErrorCode.DRIVER_NOT_ACCEPTED, f"{spec.driver_id} is not {DRIVER_ID}")
        if not _IMAGE_BY_DIGEST.match(spec.image_uri):
            raise DriverError(
                ErrorCode.IMAGE_UNPINNED, f"{spec.image_uri!r} is not <repo>@sha256:<digest>"
            )
        self._check_config(spec.config)
        s, cfg = self.settings, spec.config
        names = function_names(
            resource_prefix=location.resource_prefix,
            environment=location.environment,
            display_slug=spec.display_slug,
            installation_id=spec.installation_id,
            source_key=spec.source_key,
            deployment_id=spec.deployment_id,
            platform_binding=spec.platform_binding,
        )
        architecture = ARCHITECTURES[spec.image_key.architecture]
        function_config: dict[str, Any] = {
            "Role": s.execution_role_arn,
            "MemorySize": int(cfg["memory_mb"]),
            "Timeout": int(cfg["timeout_seconds"]),
            "EphemeralStorage": {"Size": int(cfg.get("ephemeral_storage_mb") or 512)},
            "Environment": {"Variables": self._environment(spec)},
            "VpcConfig": {
                "SubnetIds": list(s.subnet_ids),
                "SecurityGroupIds": list(s.security_group_ids),
            },
            "LoggingConfig": {"LogFormat": "Text", "LogGroup": names.log_group},
        }
        digest = content_hash(
            {"image": spec.image_uri, "architecture": architecture, "config": function_config}
        )
        description = version_description(spec.version, digest)
        tags = s.tags()
        steps = [
            PlanStep(
                order=0,
                action="create",
                resource_type=ResourceType.LOG_GROUP.value,
                physical_name=names.log_group,
                registry_type=ResourceType.LOG_GROUP.value,
                params={
                    "operation": Op.CREATE_LOG_GROUP,
                    "request": {"logGroupName": names.log_group, "tags": tags},
                    "retention_days": s.log_retention_days,
                    "arn": s.log_group_arn(names.log_group),
                },
            ),
            PlanStep(
                order=1,
                action="create",
                resource_type=ResourceType.LAMBDA.value,
                physical_name=names.function,
                registry_type=ResourceType.LAMBDA.value,
                params={
                    "operation": Op.CREATE_FUNCTION,
                    "request": {
                        "FunctionName": names.function,
                        "PackageType": "Image",
                        "Code": {"ImageUri": spec.image_uri},
                        "Architectures": [architecture],
                        "Description": f"runtime model {spec.model_id}",
                        "Publish": False,
                        "Tags": tags,
                        **function_config,
                    },
                    "arn": s.function_arn(names.function),
                },
            ),
            PlanStep(
                order=2,
                action="update",
                resource_type="lambda_version",
                physical_name=names.function,
                registry_type=ResourceType.LAMBDA.value,
                params={"operation": Op.PUBLISH_VERSION, "description": description},
            ),
            PlanStep(
                order=3,
                action="update",
                resource_type="lambda_alias",
                physical_name=names.function,
                registry_type=ResourceType.LAMBDA.value,
                params={"operation": Op.SET_ALIAS, "alias": ALIAS, "description": description},
            ),
        ]
        reserved = cfg.get("reserved_concurrency")
        if reserved is not None:
            steps.append(
                PlanStep(
                    order=4,
                    action="update",
                    resource_type="lambda_concurrency",
                    physical_name=names.function,
                    registry_type=ResourceType.LAMBDA.value,
                    params={"operation": Op.PUT_CONCURRENCY, "reserved": int(reserved)},
                )
            )
        return _Built(
            names=names,
            description=description,
            function_config=function_config,
            image_uri=spec.image_uri,
            architecture=architecture,
            steps=steps,
        )

    @staticmethod
    def _quota_requests(config: Mapping[str, Any]) -> list[QuotaRequest]:
        reserved = config.get("reserved_concurrency")
        if reserved:
            return [
                QuotaRequest(service=QUOTA_SERVICE, quota=f"{QUOTA_NAME}:reserved", amount=reserved)
            ]
        return [QuotaRequest(service=QUOTA_SERVICE, quota=QUOTA_NAME, amount=1)]

    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan:
        built = self._build(desired, location)
        if isinstance(observed, LambdaObserved):
            present = set(observed.present)
            serving = observed.live_description == built.description

            def needed(step: PlanStep) -> bool:
                op = step.params["operation"]
                if step.action == "create":
                    return step.physical_name not in present
                if op in (Op.PUBLISH_VERSION, Op.SET_ALIAS):
                    return not serving
                return observed.reserved_concurrency != step.params.get("reserved")

            steps = [s for s in built.steps if needed(s)]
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
            quota_requests=self._quota_requests(desired.config),
        )

    # -- registry ------------------------------------------------------------------

    def _row(self, step: PlanStep, deployment_id: str) -> RegistryRow:
        assert step.registry_type is not None
        return RegistryRow(
            resource_type=step.registry_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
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

    # -- reads -----------------------------------------------------------------------

    def _get_function(self, name: str) -> dict[str, Any] | None:
        try:
            return self._call(self.clients.lambda_.get_function, FunctionName=name)
        except ClientError as exc:
            if is_not_found(exc):
                return None
            raise

    def _get_alias(self, name: str) -> dict[str, Any] | None:
        try:
            return self._call(self.clients.lambda_.get_alias, FunctionName=name, Name=ALIAS)
        except ClientError as exc:
            if is_not_found(exc):
                return None
            raise

    def _version_with(self, name: str, description: str) -> str | None:
        marker: str | None = None
        while True:
            kwargs: dict[str, Any] = {"FunctionName": name, "MaxItems": 50}
            if marker:
                kwargs["Marker"] = marker
            resp = self._call(self.clients.lambda_.list_versions_by_function, **kwargs)
            for v in resp.get("Versions", []):
                if v.get("Version") != "$LATEST" and v.get("Description") == description:
                    return str(v["Version"])
            marker = resp.get("NextMarker")
            if not marker:
                return None

    def _concurrency(self, name: str) -> int | None:
        resp = self._call(self.clients.lambda_.get_function_concurrency, FunctionName=name)
        value = resp.get("ReservedConcurrentExecutions")
        return None if value is None else int(value)

    def _wait_ready(self, name: str) -> dict[str, Any] | None:
        """``$LATEST``'s configuration once it is ``Active`` with no update running.

        ``None`` when the wait ran out. A ``Failed`` state or update raises
        ``PROVISION_FAILED`` with Lambda's reason.
        """
        waited = 0
        while True:
            cfg = self._call(self.clients.lambda_.get_function_configuration, FunctionName=name)
            state, update = cfg.get("State"), cfg.get("LastUpdateStatus")
            if state == "Failed" or update == "Failed":
                reason = cfg.get("StateReason") or cfg.get("LastUpdateStatusReason") or ""
                raise DriverError(ErrorCode.PROVISION_FAILED, f"{name}: {state}/{update} {reason}")
            if state == "Active" and update in (None, "Successful"):
                return cfg
            if waited >= self._activation_wait:
                return None
            self._sleep(self._poll)
            waited += self._poll

    # -- provision -------------------------------------------------------------------

    def _run_step(self, deployment_id: str, step: PlanStep) -> tuple[str, RegistryRow | None]:
        op = step.params["operation"]
        name = step.physical_name
        lam = self.clients.lambda_
        if op == Op.CREATE_LOG_GROUP:
            existing = describe_log_group(self.clients, name)
            retention = int(step.params["retention_days"])
            if existing is not None:
                tags = self.clients.logs.list_tags_for_resource(resourceArn=step.params["arn"]).get(
                    "tags", {}
                )
                self._require_owned(tags, name)
                if existing.get("retentionInDays") != retention:
                    self.clients.logs.put_retention_policy(
                        logGroupName=name, retentionInDays=retention
                    )
                return "present", None
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            self.clients.logs.create_log_group(**step.params["request"])
            self.clients.logs.put_retention_policy(logGroupName=name, retentionInDays=retention)
            return "created", row
        if op == Op.CREATE_FUNCTION:
            existing = self._get_function(name)
            if existing is not None:
                self._require_owned(existing.get("Tags") or {}, name)
                return "present", None
            row = self._row(step, deployment_id)
            self._register(row, step.params["arn"])
            self._call(lam.create_function, **step.params["request"])
            return "created", row
        if op == Op.PUBLISH_VERSION:
            description = step.params["description"]
            if self._version_with(name, description) is None:
                self._call(
                    lam.publish_version, conflict=True, FunctionName=name, Description=description
                )
            return "updated", None
        if op == Op.SET_ALIAS:
            description = step.params["description"]
            version = self._version_with(name, description)
            if version is None:
                raise RuntimeError(f"{name}: no published version is {description!r}")
            alias = self._get_alias(name)
            if alias is None:
                self._call(
                    lam.create_alias,
                    FunctionName=name,
                    Name=ALIAS,
                    FunctionVersion=version,
                    Description=description,
                )
            elif alias.get("FunctionVersion") != version:
                self._call(
                    lam.update_alias,
                    FunctionName=name,
                    Name=ALIAS,
                    FunctionVersion=version,
                    Description=description,
                )
            return "updated", None
        if op == Op.PUT_CONCURRENCY:
            reserved = int(step.params["reserved"])
            if self._concurrency(name) != reserved:
                self._call(
                    lam.put_function_concurrency,
                    FunctionName=name,
                    ReservedConcurrentExecutions=reserved,
                )
            return "updated", None
        raise ValueError(f"unknown step operation {op!r}")

    def provision(self, plan: Plan) -> LambdaProvisionResult:
        created: list[str] = []
        present: list[str] = []
        registered: list[RegistryRow] = []
        deferred: list[str] = []
        active: bool | None = None
        function = plan.physical_names[PhysicalName.FUNCTION]
        for step in sorted(plan.steps, key=lambda s: s.order):
            op = step.params["operation"]
            if op in _AFTER_ACTIVE:
                if active is None:
                    active = self._wait_ready(function) is not None
                if not active:
                    deferred.append(op)
                    continue
            outcome, row = self._run_step(plan.deployment_id, step)
            if step.action != "create":
                continue
            if outcome == "created" and row is not None:
                created.append(step.physical_name)
                registered.append(row)
            else:
                present.append(step.physical_name)
        return LambdaProvisionResult(
            created=created,
            already_present=present,
            registered=registered,
            deferred=deferred,
            provisioning_deadline_seconds=PROVISIONING_DEADLINE_SECONDS if deferred else None,
        )

    # -- observe / descriptor / probe ------------------------------------------------

    def observe(self, deployment: DeploymentRecord) -> LambdaObserved:
        names = FunctionNames.from_physical_names(deployment.physical_names)
        present: list[str] = []
        if describe_log_group(self.clients, names.log_group) is not None:
            present.append(names.log_group)
        function = self._get_function(names.function)
        if function is None:
            return LambdaObserved(phase="absent", present=present)
        present.append(names.function)
        cfg = function.get("Configuration") or {}
        state, update = cfg.get("State"), cfg.get("LastUpdateStatus")
        alias = self._get_alias(names.function)
        live_version = alias.get("FunctionVersion") if alias else None
        live_description = alias.get("Description") if alias else None
        served = version_of_description(live_description)
        reserved = (function.get("Concurrency") or {}).get("ReservedConcurrentExecutions")
        common = {
            "state": state,
            "last_update_status": update,
            "live_version": live_version,
            "live_description": live_description,
            "reserved_concurrency": None if reserved is None else int(reserved),
            "present": present,
            "versions": [served] if served else [],
        }
        if state == "Failed" or (update == "Failed" and alias is None):
            reason = cfg.get("StateReason") or cfg.get("LastUpdateStatusReason") or state
            return LambdaObserved(phase="failed", reason=f"{state}/{update}: {reason}", **common)
        if state in ("Pending", None) or (update == "InProgress" and alias is None):
            return LambdaObserved(phase="provisioning", reason=f"{state}/{update}", **common)
        if update == "InProgress":
            return LambdaObserved(phase="updating", reason="update in progress", **common)
        # ``Inactive`` (an idle function Lambda reclaimed) is ready: the next invoke
        # restores it.
        if self._routing.is_stopped(deployment):
            return LambdaObserved(phase="draining", **common)
        return LambdaObserved(phase="ready", **common)

    def build_descriptor(
        self, deployment: DeploymentRecord, observed: Observed
    ) -> TargetDescriptor:
        s = self.settings
        function = deployment.physical_names[PhysicalName.FUNCTION]
        return TargetDescriptor(
            deployment_id=deployment.deployment_id,
            location_id=deployment.location_id,
            driver_id=DRIVER_ID,
            driver_version=deployment.driver_version,
            profile=deployment.profile_class,
            version=observed.versions[0] if observed.versions else deployment.version,
            mode="sync",
            image_key=deployment.image_key,
            endpoint_name=None,
            function_alias_arn=s.function_arn(function, ALIAS),
            gateway=None,
            io=None,
            invocation_timeout_seconds=int(deployment.config["timeout_seconds"]),
            billing={
                "basis": "invocation_duration",
                "memoryMb": str(int(deployment.config["memory_mb"])),
                "architecture": ARCHITECTURES[deployment.image_key.architecture],
                "region": s.region,
                "accountId": s.account_id,
            },
        )

    def probe(self, deployment: DeploymentRecord) -> ProbeResult:
        observed = self.observe(deployment)
        if observed.phase == "absent":
            return ProbeResult(health="absent", reason="function not found")
        if observed.phase == "failed":
            return ProbeResult(health="unhealthy", reason=observed.reason)
        if observed.phase == "draining":
            return ProbeResult(health="degraded", reason="routes stopped (draining)")
        if observed.phase in ("provisioning", "updating"):
            return ProbeResult(health="degraded", reason=observed.reason)
        if observed.live_version is None:
            return ProbeResult(health="degraded", reason=f"no {ALIAS} alias yet")
        return ProbeResult(health="healthy")

    # -- upgrade -------------------------------------------------------------------------

    def _result(
        self,
        plan: Plan,
        state: UpgradeState,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        preserved: bool = True,
    ) -> LambdaUpgradeResult:
        return LambdaUpgradeResult(
            plan=plan,
            succeeded=state == "applied",
            previous_version_preserved=preserved and state != "applied",
            state=state,
            reason=reason,
            error_code=error_code,
        )

    @staticmethod
    def _latest_matches(cfg: Mapping[str, Any], built: _Built) -> bool:
        want = built.function_config
        vpc = cfg.get("VpcConfig") or {}
        return (
            cfg.get("Role") == want["Role"]
            and cfg.get("MemorySize") == want["MemorySize"]
            and cfg.get("Timeout") == want["Timeout"]
            and (cfg.get("EphemeralStorage") or {}).get("Size") == want["EphemeralStorage"]["Size"]
            and ((cfg.get("Environment") or {}).get("Variables") or {})
            == want["Environment"]["Variables"]
            and sorted(vpc.get("SubnetIds") or []) == sorted(want["VpcConfig"]["SubnetIds"])
            and sorted(vpc.get("SecurityGroupIds") or [])
            == sorted(want["VpcConfig"]["SecurityGroupIds"])
            and (cfg.get("LoggingConfig") or {}).get("LogGroup")
            == want["LoggingConfig"]["LogGroup"]
        )

    def upgrade(
        self, deployment: DeploymentRecord, to_version: DeploymentSpec
    ) -> LambdaUpgradeResult:
        """Update ``$LATEST``, publish, then move ``live``. Resumable at every step."""
        built = self._build(to_version, self._location())
        plan = Plan(
            deployment_id=deployment.deployment_id,
            driver_id=DRIVER_ID,
            driver_version=to_version.driver_version,
            steps=[s for s in built.steps if s.action == "update"],
            physical_names=built.names.physical_names(),
            quota_requests=self._quota_requests(to_version.config),
        )
        name = deployment.physical_names[PhysicalName.FUNCTION]
        function = self._get_function(name)
        if function is None:
            return self._result(plan, "failed", reason="function not found", preserved=False)
        alias = self._get_alias(name)
        if alias is not None and alias.get("Description") == built.description:
            return self._result(plan, "applied")
        lam = self.clients.lambda_
        try:
            cfg = self._wait_ready(name)
            if cfg is None:
                return self._result(plan, "pending", reason="a function update is in progress")
            image = (function.get("Code") or {}).get("ImageUri")
            arch = (cfg.get("Architectures") or ["x86_64"])[0]
            if image != built.image_uri or arch != built.architecture:
                self._call(
                    lam.update_function_code,
                    conflict=True,
                    FunctionName=name,
                    ImageUri=built.image_uri,
                    Architectures=[built.architecture],
                )
                cfg = self._wait_ready(name)
                if cfg is None:
                    return self._result(plan, "pending", reason="UpdateFunctionCode running")
            if not self._latest_matches(cfg, built):
                self._call(
                    lam.update_function_configuration,
                    conflict=True,
                    FunctionName=name,
                    **built.function_config,
                )
                if self._wait_ready(name) is None:
                    return self._result(
                        plan, "pending", reason="UpdateFunctionConfiguration running"
                    )
            for step in plan.steps:
                self._run_step(deployment.deployment_id, step)
        except (ClientError, RuntimeModelError, RuntimeError) as exc:
            # The alias moves last: whatever failed, ``live`` still serves the old version.
            return self._result(
                plan,
                "rolled_back",
                error_code=ErrorCode.UPGRADE_ROLLED_BACK.value,
                reason=f"upgrade: {exc}",
            )
        return self._result(plan, "applied")

    # -- drain / delete ------------------------------------------------------------------

    def drain(self, deployment: DeploymentRecord) -> LambdaDrainResult:
        self._routing.stop(deployment)
        self._sleep(self._route_ttl)
        in_flight = int(deployment.config["timeout_seconds"])
        return LambdaDrainResult(
            drained=True,
            waited_seconds=self._route_ttl,
            in_flight_bound_seconds=in_flight,
            drain_bound_seconds=self._route_ttl + in_flight,
        )

    def _deployment_rows(self, deployment: DeploymentRecord) -> list[RegistryRow]:
        names = FunctionNames.from_physical_names(deployment.physical_names)
        did = deployment.deployment_id
        return [
            RegistryRow(
                resource_type=ResourceType.LAMBDA.value,
                physical_id=names.function,
                parent_entity_id=did,
            ),
            RegistryRow(
                resource_type=ResourceType.LOG_GROUP.value,
                physical_id=names.log_group,
                parent_entity_id=did,
            ),
        ]

    def _delete_if_present(self, row: RegistryRow) -> bool:
        """Probe first: the delete IAM is tag-conditioned, so a missing resource is denied."""
        if not self.cleanup.exists(row):
            return True
        self.cleanup.delete(row)
        return not self.cleanup.exists(row)

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        deleted: list[str] = []
        remaining: list[RegistryRow] = []
        function_left = False
        for row in self._deployment_rows(deployment):
            if function_left and row.resource_type == ResourceType.LOG_GROUP.value:
                # Keep the logs of a function that is still there.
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
                function_left = function_left or row.resource_type == ResourceType.LAMBDA.value
        return DeleteResult(deleted=deleted, remaining_registry_rows=remaining)

    def delete_rows(self, rows: Sequence[RegistryRow]) -> list[RegistryRow]:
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
    _logger.warning(
        "lambda-container cleanup failed",
        extra={
            "resource_type": row.resource_type,
            "physical_id": row.physical_id,
            "error": repr(exc)[:500],
        },
    )
