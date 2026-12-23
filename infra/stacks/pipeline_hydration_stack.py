"""CDK stack — hydration: seed the shipped library + hydrate starter content.

This stack:
1. Publishes the whole shipped catalog and registers every hydrated pipeline
   template in the Templates Service DynamoDB table (via
   :class:`PlatformTemplateSeeder`).
2. Calls ``POST /templates/hydrate`` for each hydration entry (the default
   pipelines and the starter skill pack) via a CloudFormation Custom Resource —
   **through the shared API Gateway with SigV4**, as the registered
   ``pipeline-hydration`` service principal. The fabricated-claims direct-invoke
   path is gone: this stack holds no ``lambda:InvokeFunction``
   grant on any API Lambda.

Adding a new default pipeline = add its template under
``extensions/templates/resources/{kind}s/{id}/{version}/`` (with
``spec.hydration.auto: true``) and register the ``(id, version)`` tuple in
``TemplatesService.HYDRATED_PIPELINE_TEMPLATES``.

Ordering guarantee: this stack depends on TemplatesServiceStack and
PipelinesServiceStack (set in app.py) so the seeder's DynamoDB table and the
shared gateway routes are present before the custom resources run. The
hydration CustomResource also explicitly depends on the seeder's
CustomResource within this stack, so every template is always registered
before hydration is attempted.

On destroy the hydration resource is a no-op — the DeprovisionStack
sweeper handles pipeline teardown.

6.3, 6.6**
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, EnvVars, SSMPaths, TemplatesService
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.core import import_alarm_topic
from constructs.core.private_access import private_api_vpc_kwargs
from constructs.domain.platform_template_seeder import (
    PlatformTemplateSeeder,
    PlatformTemplateSeederProps,
)


@dataclass
class PipelineHydrationStackProps:
    """Properties for :class:`PipelineHydrationStack`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming (e.g., ``ml2``).
        hydration_tenant_id: Tenant the deploy hydrates into. A parameter, not a
            constant: per-tenant hydration at provisioning is a caller
            change, and the deploy is just one caller.
        log_retention: CloudWatch log retention; uses project default when None.
    """

    environment: str
    resource_prefix: str
    hydration_tenant_id: str = "default"
    log_retention: logs.RetentionDays | None = None
    #: ``reframe.enabled``. False: the reframe default pipelines
    #: (``TemplatesService.REFRAME_PIPELINE_TEMPLATE_IDS``) are not hydrated.
    reframe_enabled: bool = True


#: Mirrors ``instantiate_default_pipelines/handler.py``'s own constants. Duplicated
#: rather than imported because the CDK app cannot import the Lambda asset's
#: modules (the asset has no package structure and the handler imports botocore at
#: module scope); ``test_pipeline_hydration_stack`` asserts the two agree, which is
#: the same treatment ``MAX_RESOURCES_PER_PACKAGE`` gets for the same reason.
HYDRATION_METRIC_NAMESPACE = "MediaLake/Hydration"
HYDRATION_FAILURES_METRIC = "HydrationFailures"


#: The files that decide what the catalog seeder writes: the three catalog manifests, the
#: module that loads and checks them, and the seeder itself.
#:
#: Relative to ``infra/stacks/``: up two to the repo root, then into the schema service package.
_SCHEMA_SRC = Path(__file__).parent.parent.parent / "backend" / "src" / "schema"
_CATALOG_INPUTS: tuple[Path, ...] = (
    _SCHEMA_SRC / "domain" / "catalog.py",
    _SCHEMA_SRC / "domain" / "catalog" / "fields.json",
    _SCHEMA_SRC / "domain" / "catalog" / "blocks.json",
    _SCHEMA_SRC / "workers" / "seed_catalog" / "handler.py",
)


def _catalog_fingerprint() -> str:
    """A hash over the catalog's content AND the seeder's behaviour.

    Both, because either changes what gets written and only one of them is obvious. A
    catalog-content hash alone would have missed the change that exposed this: the seeder gained the
    namespace claim that reserves each catalog namespace, ``domain/catalog.py`` did not move, and on
    an already-seeded environment the resource's properties were identical so CloudFormation sent no
    Update — the fix deployed and did nothing.

    A MISSING file raises rather than hashing to a constant. Silently fingerprinting nothing would
    freeze the resource at one value, which is the failure this function exists to remove — and it
    would do it quietly, at synth, on every subsequent deploy.
    """
    digest = hashlib.sha256()
    for path in _CATALOG_INPUTS:
        if not path.is_file():
            raise FileNotFoundError(
                f"Cannot fingerprint the catalog seeder: {path} is missing. Without it the "
                "custom resource would never re-run and a catalog change would deploy inert."
            )
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _is_reframe_pipeline(entry: dict) -> bool:
    """Whether a hydration entry is a default pipeline only reframing uses."""
    return (
        entry.get("plane") == "internal_template"
        and entry.get("entry_id") in TemplatesService.REFRAME_PIPELINE_TEMPLATE_IDS
    )


def _grant_hydration_metric(fn: lambda_.Function) -> None:
    """Allow ``fn`` to publish the hydration health metric, and only that.

    ``cloudwatch:PutMetricData`` takes no resource ARN, so the namespace condition
    is the only scoping available — and it is worth applying: without it, an
    identity granted "publish a metric" can publish into every namespace in the
    account, including ones alarms already watch.
    """
    fn.add_to_role_policy(
        iam.PolicyStatement(
            sid="PublishHydrationHealthMetric",
            actions=["cloudwatch:PutMetricData"],
            resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": HYDRATION_METRIC_NAMESPACE}},
        )
    )


class PipelineHydrationStack(Stack):
    """CDK Stack that seeds and live-instantiates the default pipelines.

    Deploys AFTER TemplatesServiceStack and PipelinesServiceStack (wired in
    app.py) and BEFORE DeprovisionStack.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineHydrationStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # ── 1. Template seeder (registers the frozen templates in DynamoDB + S3) ─
        seeder = PlatformTemplateSeeder(
            self,
            "PlatformTemplateSeeder",
            props=PlatformTemplateSeederProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                log_retention=log_retention,
            ),
        )

        # ── 2. Hydration Lambda (signed HTTP client) ────────────────
        handler_path = (
            Path(__file__).parent.parent / "custom_resources" / "instantiate_default_pipelines"
        )

        fn_name = f"{props.resource_prefix}-{props.environment}-pipeline-hydration-instantiate"

        instantiate_log_group = logs.LogGroup(
            self,
            "InstantiateLogGroup",
            log_group_name=f"/aws/lambda/{fn_name}",
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # The shared API Gateway endpoint (including the /v1 stage) — hydration
        # travels through the platform authorizer like every other caller.
        api_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        instantiate_fn = lambda_.Function(
            self,
            "InstantiateFn",
            function_name=fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(10),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description=(
                "CDK custom resource: hydrates the default pipelines and starter "
                "content through POST /templates/hydrate (SigV4, shared gateway)."
            ),
            log_group=instantiate_log_group,
            **private_api_vpc_kwargs(
                self, resource_prefix=props.resource_prefix, environment=props.environment
            ),
            environment={
                EnvVars.PLATFORM_API_BASE_URL: api_endpoint,
                # The health metric's only dimension. Without it the handler skips
                # the metric rather than publishing an undimensioned one the alarm
                # would not match.
                "ENVIRONMENT": props.environment,
            },
        )

        # ── IAM: execute-api only ─────────────────────────────────
        # No lambda:InvokeFunction on any API Lambda: a direct invoke bypasses the
        # platform authorizer, which was the entire defect class this stack
        # carried. The signed HTTPS call is the one cross-service authority.
        instantiate_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineHydrationInvokeSharedApi",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/*/*"],
            )
        )
        # PutMetricData carries no resource ARN — the namespace condition is the
        # only scoping CloudWatch offers, and it is worth having: this identity can
        # publish hydration health and nothing else.
        _grant_hydration_metric(instantiate_fn)

        # ── 3. Provider + CustomResource ─────────────────────────────────────────
        provider = CustomResourceProvider(
            self,
            "InstantiateCRProvider",
            props=CustomResourceProviderProps(
                handler=instantiate_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # The hydration entry list: every default pipeline (internal-template
        # plane) plus the starter skill pack (package plane). The target tenant
        # is stamped per entry HERE — it is a parameter of the call all the way
        # down, so provisioning-time hydration into another tenant is a
        # different caller passing a different tenant, not a different code path.
        entries = [
            {**entry, "tenant_id": props.hydration_tenant_id}
            for entry in seeder.hydration_entries
            if props.reframe_enabled or not _is_reframe_pipeline(entry)
        ]

        # ── 1c. V2 schema catalog ────────────────────────────────────────────────
        # Triggered HERE rather than in SchemaServiceStack so the platform's schema lands at
        # the END of the deployment, after every service that reads it exists. The function
        # itself lives with its domain (SchemaServiceStack owns the table, the domain layer
        # and the SYSTEM-partition IAM fence); this stack only fires it.
        #
        # Imported by deterministic NAME rather than a cross-stack ref: an export would make
        # SchemaServiceStack wait on this stack's consumers and CDK refuses the cycle. The name
        # is the same one LambdaFactory builds, so a rename breaks the deploy loudly here
        # instead of silently skipping the seed.
        self._seed_catalog(props)

        instantiate_cr = CustomResource(
            self,
            "InstantiateCR",
            service_token=provider.service_token,
            properties={
                # JSON-encoded so nested values survive CloudFormation's
                # property stringification untouched. Changing the hydrated
                # set re-runs the (idempotent) hydration on deploy.
                "EntriesJson": json.dumps(entries),
                # Template CONTENT, not just the version list. A body.json fix
                # that does not bump the version leaves EntriesJson identical,
                # so without this CloudFormation would never re-run hydration
                # and the corrected template would never reach the pipelines.
                "BundleHash": seeder.bundle_hash,
            },
        )

        # The instantiation must wait for the seeder to finish registering the
        # templates before it tries to import them. Prompts a hydrated pipeline
        # binds are hydration entries themselves (TemplatesService.HYDRATED_PROMPTS,
        # ordered first in ``hydration_entries``), not a separate seeder.
        instantiate_cr.node.add_dependency(seeder)

        # ── 4. Detection: the hydration failure alarm ───────────────
        self._failure_alarm = cloudwatch.Alarm(
            self,
            "HydrationFailureAlarm",
            alarm_name=f"{props.resource_prefix}-{props.environment}-hydration-failures",
            alarm_description=(
                "Hydration reported at least one failed entry, or stopped reporting "
                "entirely. A stack-failing custom resource only tells whoever ran the "
                "deploy; this is what notices a seed that goes missing afterwards. "
                "Remediation is the reconciliation sweep in this stack — it re-runs "
                "POST /templates/hydrate, which is idempotent per (tenant, entry, "
                "version)."
            ),
            metric=cloudwatch.Metric(
                namespace=HYDRATION_METRIC_NAMESPACE,
                metric_name=HYDRATION_FAILURES_METRIC,
                dimensions_map={"Environment": props.environment},
                period=Duration.hours(TemplatesService.HYDRATION_SWEEP_SCHEDULE_HOURS),
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            # The handler publishes 0 on every clean run, which is what makes this
            # safe: missing data here means hydration stopped reporting at all, and
            # a sweep that is not running is the failure mode with no other symptom.
            # The evaluation period matches the sweep's cadence so one missed sweep
            # is one missing datapoint.
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
        )
        self._failure_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(
                import_alarm_topic(
                    self,
                    "PlatformAlarmTopic",
                    resource_prefix=props.resource_prefix,
                    environment=props.environment,
                )
            )
        )

        # ── 5. Remediation: the scheduled reconciliation sweep ──────
        # Same asset as the custom resource, different entry point (``sweep.handler``):
        # the SigV4 client, the `pipeline-hydration` identity, the reconcile loop and
        # the health metric are already there and already exercised at deploy. A sweep
        # with its own copy would be a second hydration mechanism, and a second place
        # an installer identity could grow.
        sweep_fn_name = f"{props.resource_prefix}-{props.environment}-hydration-sweep"
        sweep_log_group = logs.LogGroup(
            self,
            "SweepLogGroup",
            log_group_name=f"/aws/lambda/{sweep_fn_name}",
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )
        sweep_fn = lambda_.Function(
            self,
            "SweepFn",
            function_name=sweep_fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="sweep.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(10),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description=(
                "Scheduled hydration reconciliation: verifies every hydration entry "
                "is live at its declared version and re-invokes POST /templates/hydrate "
                "on gaps."
            ),
            log_group=sweep_log_group,
            **private_api_vpc_kwargs(
                self, resource_prefix=props.resource_prefix, environment=props.environment
            ),
            environment={
                # Same key as the CR above: `sweep.py` imports from `handler`, which reads
                # `PLATFORM_API_BASE_URL` and raises without it. This site kept the old
                # older per-service spelling through the merge because only the CR's copy
                # conflicted — left as-is the scheduled sweep would have raised
                # `RuntimeError("PLATFORM_API_BASE_URL is not configured")` on every run.
                EnvVars.PLATFORM_API_BASE_URL: api_endpoint,
                "ENVIRONMENT": props.environment,
            },
        )
        sweep_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="HydrationSweepInvokeSharedApi",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/*/*"],
            )
        )
        _grant_hydration_metric(sweep_fn)

        events.Rule(
            self,
            "HydrationSweepSchedule",
            rule_name=f"{props.resource_prefix}-{props.environment}-hydration-sweep",
            description=(
                "Reconciliation sweep: re-runs hydration for every declared entry so a "
                "seed deleted or drifted between deploys is restored."
            ),
            schedule=events.Schedule.rate(
                Duration.hours(TemplatesService.HYDRATION_SWEEP_SCHEDULE_HOURS)
            ),
            targets=[
                events_targets.LambdaFunction(
                    sweep_fn,
                    # The entry list rides the rule's own Input, generated at synth
                    # from the SAME seeder property the custom resource uses — so the
                    # deploy and the sweep cannot disagree about what the deployment
                    # promises, and no 4 KB environment-variable budget sits between
                    # them.
                    event=events.RuleTargetInput.from_object({"entries": entries}),
                    retry_attempts=0,
                )
            ],
        )
        self._sweep_fn = sweep_fn

    @property
    def failure_alarm(self) -> cloudwatch.Alarm:
        """The hydration failure alarm (detection half of the AC's last clause)."""
        return self._failure_alarm

    @property
    def sweep_fn(self) -> lambda_.Function:
        """The scheduled reconciliation sweep (remediation half)."""
        return self._sweep_fn

    def _seed_catalog(self, props: PipelineHydrationStackProps) -> None:
        """Fire the V2 catalog seeder — additive, idempotent, and safe to re-run.

        Re-running adds only what the catalog has gained: a field is never rewritten (a published
        major snapshots its fields, so a change would alter what that major already means and a
        type change would need a reindex), a published major is immutable, and mounts are added
        but never removed. So this resource can never produce a breaking change — which is what
        makes re-running it cheap and correct rather than a risk.

        **The re-run trigger is DERIVED, because the manual one did not work.** This carried a
        ``Version: "1"`` property with a comment calling a bump "the correct habit". A habit is not
        a mechanism, and the first change to land proved it: the seeder gained the namespace CLAIM
        that reserves each catalog namespace, the deploy went out green, and nothing re-ran —
        ``Version`` was still ``"1"``, so CloudFormation sent no Update and the platform's
        namespaces stayed unreserved on an already-seeded environment. The code was right, deployed,
        and inert.

        So the property is a fingerprint of the two things that actually decide what this seeder
        writes:

        * ``domain/catalog.py`` — the fields, blocks, profiles and mounts themselves, so adding a
          platform field re-seeds; and
        * ``workers/seed_catalog/handler.py`` — what the seeder DOES with them, so changing what
          it writes re-seeds too. That is the half a catalog-only hash would have missed, and the
          half that was missed.

        This is ``PlatformTemplateSeeder.bundle_hash``'s fix applied to the same class of bug: the
        template seeder had to start hashing template CONTENT because a ``body.json`` correction
        that did not bump a version left the resource's properties identical and the fix never
        reached the pipelines.
        """
        seeder_name = f"{props.resource_prefix}-{props.environment}-schema-catalog-seeder"
        seeder_fn = lambda_.Function.from_function_name(self, "ImportedCatalogSeeder", seeder_name)
        provider = CustomResourceProvider(
            self,
            "CatalogSeederProvider",
            props=CustomResourceProviderProps(
                handler=seeder_fn,
                log_retention=props.log_retention
                or CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        self._catalog_cr = CustomResource(
            self,
            "CatalogSeederCR",
            service_token=provider.service_token,
            properties={"CatalogFingerprint": _catalog_fingerprint()},
        )
