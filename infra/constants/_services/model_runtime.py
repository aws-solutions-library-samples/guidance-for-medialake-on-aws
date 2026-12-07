"""Constants for the model runtime control plane.

Edit the class here; it is re-exported from the ``constants`` package unchanged.

Two name spaces matter, and they must never overlap:

* ``{prefix}-{env}-modelctl-*`` — everything CDK owns (this stack's table, bucket,
  repository, roles, topics, rule, secret and Lambdas). CloudFormation deletes these.
* ``{prefix}-{env}-model-*`` — reserved for the resources the runtime worker creates and
  registers (SageMaker models, endpoint configs, endpoints, alarms, model Lambdas). The
  deprovision sweeper deletes these. A CDK name in this namespace would make the worker's
  IAM, which is scoped to it, able to delete a CloudFormation resource.
"""

from __future__ import annotations

import re


class ModelRuntime:
    """Names, tags and limits for ``ModelRuntimeStack``."""

    #: The reserved prefix segment for every CDK-owned control-plane resource.
    CONTROL_PLANE_SEGMENT = "modelctl"
    #: The reserved prefix segment for every runtime-created resource (worker-owned).
    RUNTIME_SEGMENT = "model"

    #: ``{prefix}`` and ``{env}`` must match this. SageMaker lowercases resource names in
    #: ARNs, so a mixed-case prefix makes the worker's name-scoped IAM patterns miss the
    #: very resources it creates.
    NAME_SEGMENT_PATTERN = re.compile(r"^[a-z0-9-]+$")

    #: Logical table name; must equal ``table_schema.TABLE_BASE_NAME``.
    TABLE_NAME = "models-runtime"

    # Short names, each prefixed ``{prefix}-{env}-modelctl-`` by :meth:`name`.
    IMAGES_REPOSITORY = "images"
    ARTIFACTS_BUCKET = "artifacts"
    RUNTIME_BOUNDARY = "runtime-boundary"
    SAGEMAKER_ASYNC_EXEC_ROLE = "sagemaker-async-exec"
    #: The shared execution role of every ``lambda-container`` function.
    LAMBDA_CONTAINER_EXEC_ROLE = "lambda-container-exec"
    #: The deploy worker's managed policy for that driver's grants.
    LAMBDA_CONTAINER_WORKER_POLICY = "lambda-container-worker"
    ASYNC_SUCCESS_TOPIC = "async-success"
    ASYNC_FAILURE_TOPIC = "async-failure"
    ENDPOINT_STATE_RULE = "endpoint-state"
    #: The reconcile schedule and its constant input.
    RECONCILE_RULE = "reconcile"
    #: Location events that re-plan ``followLocationSet`` Models.
    REPLAN_RULE = "replan"
    #: The schedule that installs and upgrades the platform-bound models (the search intent
    #: router): Search depends on it, so nobody installs it by hand.
    PLATFORM_MODELS_RULE = "platform-models"
    REPLAN_DETAIL_TYPES = (
        "ModelLocationEnabled",
        "ModelLocationDegraded",
        "ModelLocationUpdated",
        "ModelLocationDecommissionRequested",
        "ModelLocationDecommissioned",
    )
    RECONCILE_RATE_MINUTES = 15
    RECONCILE_INPUT = {"action": "reconcile"}
    PLATFORM_MODELS_RATE_MINUTES = 30
    PLATFORM_MODELS_INPUT = {"action": "ensure_platform_models"}
    HUB_IMPORT_SECRET = "hub-import-token"
    DEPLOY_MODEL_FUNCTION = "deploy-model"
    #: The worker's handler inside the ``runtime`` bundle root (relative imports, like the API).
    DEPLOY_MODEL_HANDLER = "runtime.workers.deploy_model.handler.handler"
    HOME_LOCATION_FUNCTION = "home-location"
    # Home side of runtime-model locations.
    LOCATION_HOME_BOUNDARY = "location-home-boundary"
    LOCATION_MANAGER_ROLE = "location-manager"
    LOCATIONS_WORKER_ROLE = "locations-worker"
    STATUS_VERIFIER_ROLE = "status-verifier"
    LOCATIONS_FUNCTION = "locations"
    LOCATIONS_HANDLER = "runtime.workers.locations.handler.handler"
    LOCATIONS_RULE = "locations-tick"
    LOCATIONS_RATE_MINUTES = 2
    STATUS_VERIFIER_FUNCTION = "status-verifier"
    #: Location code (agent, gateway, runtime layer) in home's ``layer-artifacts`` bucket and in
    #: each satellite's artifact bucket; equal to ``foundation.template.CODE_PREFIX``.
    LOCATION_CODE_PREFIX = "modelctl/location-code/"
    STATUS_VERIFIER_HANDLER = "runtime.workers.status_verifier.handler.handler"
    STATUS_BUS = "status"
    STATUS_RULE = "status-verify"
    STATUS_REFUSED_ALARM = "status-refused"
    METRIC_STATUS_REFUSALS = "StatusRefusals"
    API_FUNCTION = "api"

    #: Runtime-model CloudWatch metrics (``backend/.../deploy_model/ports.py``). The
    #: worker's ``cloudwatch:PutMetricData`` is conditioned on this namespace, and
    #: Powertools adds the ``service`` dimension the alarms match.
    METRICS_NAMESPACE = "MediaLake/ModelRuntime"
    METRICS_SERVICE = "models-runtime"
    METRIC_ROLLBACK_FAILED = "RollbackFailed"
    METRIC_CLEANUP_PENDING = "CleanupPending"
    METRIC_RESOURCE_MISSING = "ResourceMissing"
    METRIC_FAILED_STALE = "FailedOverOneHour"
    METRIC_CAPACITY_STALE = "CapacityWaitOverSixHours"
    METRIC_PAST_DEADLINE = "PastDeadline"
    METRIC_ORPHANS_FOUND = "OrphansFound"
    METRIC_RECONCILE_RUNS = "ReconcileRuns"
    #: ``{prefix}-{env}-modelctl-<alarm>`` → the reconcile gauge it watches (>= 1 alarms).
    ALARMS = {
        "rollback-failed": METRIC_ROLLBACK_FAILED,
        "cleanup-pending": METRIC_CLEANUP_PENDING,
        "resource-missing": METRIC_RESOURCE_MISSING,
        "failed-over-1h": METRIC_FAILED_STALE,
        "capacity-wait-over-6h": METRIC_CAPACITY_STALE,
        "past-deadline": METRIC_PAST_DEADLINE,
        "orphans-found": METRIC_ORPHANS_FOUND,
    }
    #: Fires when reconcile stops publishing ``ReconcileRuns`` for two schedule periods.
    LIVENESS_ALARM = "reconcile-liveness"
    #: ``models.runtime.experimental_drivers`` as the worker reads it (nonprod only).
    EXPERIMENTAL_DRIVERS_ENV = "MODELS_RUNTIME_EXPERIMENTAL_DRIVERS"
    #: ``modelctl-api`` hands each confirmed mutation to ``deploy_model`` by this name
    #: (``backend/.../infra/worker_invoker.py``; asynchronous ``lambda:Invoke``, task 1.5).
    DEPLOY_MODEL_FUNCTION_ENV = "MODELCTL_DEPLOY_MODEL_FUNCTION_NAME"

    #: The nested API Gateway resource the ``modelctl-api`` Lambda serves (correction 148).
    API_RESOURCE_PATH = "models/runtime"

    # ── The model-build workflow ───────────
    #: ``{prefix}-{env}-modelctl-build``: the standard state machine install/upgrade start.
    BUILD_STATE_MACHINE = "build"
    #: ``modelctl-api`` starts it by this ARN (``backend/.../infra/build_aws.py``).
    BUILD_STATE_MACHINE_ENV = "MODELCTL_BUILD_STATE_MACHINE_ARN"
    #: ``{prefix}-{env}-modelctl-build-<runHash>``: the ephemeral staging roles. The ONLY
    #: names the role manager may create, the state machine may pass, and the boundary
    #: exempts from its IAM-change deny. No CDK-owned IAM role may take this shape.
    BUILD_ROLE_SEGMENT = "build-"
    #: The static CodeBuild roles (deliberately outside ``build-*``).
    IMAGE_BUILD_ROLE = "image-build"
    STAGING_STATIC_ROLE = "staging-static"
    #: ``{prefix}-{env}-modelctl-image-build-<arch>`` and ``…-staging`` projects.
    IMAGE_BUILD_PROJECT = "image-build"
    STAGING_PROJECT = "staging"
    #: Native build images per model architecture (no QEMU, as for the pipeline images).
    IMAGE_ARCHITECTURES = ("amd64", "arm64")
    IMAGE_BUILD_TIMEOUT_MINUTES = 90
    STAGING_TIMEOUT_MINUTES = 180
    IMAGE_BUILDSPEC = "layers/build_config/buildspec-model-image.yml"
    STAGING_BUILDSPEC = "layers/build_config/buildspec-model-staging.yml"
    #: The replicator: copies one ArtifactSet into one location.
    REPLICATOR_PROJECT = "replicator"
    #: ``{prefix}-{env}-modelctl-replicator-build``; foundations trust exactly this name.
    REPLICATOR_ROLE = "replicator-build"
    REPLICATOR_BUILDSPEC = "layers/build_config/buildspec-model-replicate.yml"
    REPLICATOR_TIMEOUT_MINUTES = 300
    #: AWS DLC registries a model image may be FROM (pull-only).
    DLC_REGISTRY_ACCOUNTS = ("763104351884", "683313688378")
    BUILD_RESOLVER_FUNCTION = "build-resolver"
    BUILD_ROLE_MANAGER_FUNCTION = "build-role-manager"
    BUILD_FINALIZER_FUNCTION = "build-finalizer"
    #: ``modelctl-preflight`` and its trusted finalizer.
    PREFLIGHT_STATE_MACHINE = "preflight"
    PREFLIGHT_FINALIZER_FUNCTION = "preflight-finalizer"
    PREFLIGHT_FINALIZER_HANDLER = "runtime.workers.preflight_finalizer.handler.handler"
    PREFLIGHT_TIMEOUT_MINUTES = 30
    BUILD_RESOLVER_HANDLER = "runtime.workers.build_resolver.handler.handler"
    BUILD_ROLE_MANAGER_HANDLER = "runtime.workers.build_role_manager.handler.handler"
    BUILD_FINALIZER_HANDLER = "runtime.workers.build_finalizer.handler.handler"
    #: The managed rule Step Functions uses for ``codebuild:startBuild.sync``.
    SFN_CODEBUILD_SYNC_RULE = "StepFunctionsGetEventForCodeBuildStartBuildRule"
    #: Bounded retry of the role-not-yet-assumable error after the role is created.
    BUILD_ROLE_RETRY_ERRORS = ("CodeBuild.InvalidInputException", "CodeBuild.AccessDeniedException")
    BUILD_ROLE_RETRY_INTERVAL_SECONDS = 10
    BUILD_ROLE_RETRY_MAX_ATTEMPTS = 6
    BUILD_ROLE_RETRY_MAX_DELAY_SECONDS = 120

    #: Health-route domain registered by ``backend/src/models/runtime/api/handler.py``.
    HEALTH_DOMAIN = "models-runtime"

    #: The closed ``platformBinding: search-intent-router``. A package that
    #: declares it installs as ``{prefix}-{env}-model-search-intent-router`` with a
    #: ``live`` alias; Search is granted invoke on exactly that future ARN.
    SEARCH_INTENT_ROUTER_BINDING = "search-intent-router"
    #: The Lambda alias every runtime model function is invoked through.
    LIVE_ALIAS = "live"

    # Artifact bucket lifecycle.
    STAGING_PREFIX = "models-staging/"
    STAGING_EXPIRATION_DAYS = 1
    ABORT_MULTIPART_DAYS = 1
    NONCURRENT_VERSION_EXPIRATION_DAYS = 7

    #: Untagged images expire after this; tagged images (every ArtifactSet digest is
    #: pushed under a tag) are never expired by lifecycle.
    UNTAGGED_IMAGE_EXPIRY_DAYS = 7

    # Ownership tags every runtime-created resource carries. The worker's
    # Create*/AddTags IAM requires the first two values and allows only these keys.
    TAG_DEPLOYMENT = "medialake:deployment"
    TAG_RESOURCE_OWNER = "medialake:resource-owner"
    TAG_LOCATION = "medialake:location"
    RESOURCE_OWNER_VALUE = "runtime-models"
    ALLOWED_TAG_KEYS = (TAG_DEPLOYMENT, TAG_RESOURCE_OWNER, TAG_LOCATION)

    #: Drivers the home location may list; the registry's acceptance
    #: state decides whether each one is listed. ``sagemaker-async`` was accepted at the
    #: sagemaker-async gate and ``lambda-container`` at the later gate, so both are listed in
    #: every deployment. Mirrors ``placement_rules.HOME_DRIVER_CANDIDATES`` in the backend.
    HOME_DRIVER_CANDIDATES = ("sagemaker-async", "lambda-container")
    #: Every registry entry is major version 1.
    HOME_DRIVER_VERSION_RANGE = ">=1 <2"

    #: Service-linked roles the worker may create on a fresh account.
    SAGEMAKER_INFERENCE_SERVICE = "inference.sagemaker.amazonaws.com"
    SAGEMAKER_AUTOSCALING_SERVICE = "sagemaker.application-autoscaling.amazonaws.com"

    #: Environments where an ``experimental`` driver can never be listed.
    PRODUCTION_ENVIRONMENTS = frozenset({"prod", "production"})

    @staticmethod
    def name(short: str, environment: str, resource_prefix: str) -> str:
        """``{prefix}-{env}-modelctl-{short}``: the only shape a CDK-owned name takes."""
        return f"{resource_prefix}-{environment}-{ModelRuntime.CONTROL_PLANE_SEGMENT}-{short}"

    @staticmethod
    def runtime_name_prefix(environment: str, resource_prefix: str) -> str:
        """``{prefix}-{env}-model-``: the runtime worker's namespace (never CDK's)."""
        return f"{resource_prefix}-{environment}-{ModelRuntime.RUNTIME_SEGMENT}-"

    @staticmethod
    def function_name(short: str) -> str:
        """The factory ``function_name`` (the factory adds ``{prefix}-{env}-``)."""
        return f"{ModelRuntime.CONTROL_PLANE_SEGMENT}-{short}"
