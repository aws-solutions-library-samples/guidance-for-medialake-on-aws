"""Runtime data S3 bucket: what services write while they run.

This module provides the :class:`RuntimeDataBucket` CDK construct which
creates the one bucket that holds everything services write at runtime:

* pipeline executions: execution-scoped payloads (``input.json`` /
  ``output.json``), node artifacts and ``metadata.json`` blobs, plus
  ``completion-buffer/``, ``pipeline-state/``, ``tenants/{tenant}/runs/`` and the
  system prefixes (``pipeline-nodes/``, ``pipeline-trigger/``, ``audio-models/``);
* ``agent-runs/{tenant}/{run}/``: recorded model calls and large tool payloads of
  agent runs;
* ``models/{tenant}/``: asynchronous model invocation output, offloaded job payloads
  and generated media;
* ``webhooks/{tenant}/{endpoint}/...``: raw webhook request bodies (claim-check),
  encrypted with the Webhooks service's own key, passed on every put;
* ``prompts/{tenant}/{prompt}/{execution}.json``: compiled prompt and variables of a
  prompt execution too large for its table item. Written by the Models service and
  the Prompts service, read by the Prompts API;
* ``activity-exports/{tenant}/{job}.{csv,ndjson}``: activity export files (audit
  domain), expired at 7 days to match their job records' TTL.

Each domain's role is granted its own prefix only; nothing holds a grant on the
whole bucket. ``models/``, ``prompts/`` and ``webhooks/`` are left out of the tenant-tag
carve-outs on purpose, so a ``TenantId``-tagged principal (a per-pipeline role) is
denied there.

Tenant isolation is enforced in two layers:

* **Bucket policy (this construct):** principals carrying a ``TenantId``
  principal tag are confined to ``executions/{aws:PrincipalTag/TenantId}/...``
  (system artifact prefixes ``pipeline-nodes/`` and ``pipeline-trigger/``
  stay readable).
* **Identity policy (provisioner):** each per-pipeline execution role is
  denied access to this bucket outside its own tenant's ``executions/``
  path (see ``backend/src/pipelines/infra/provisioner.py``).

Untagged principals are governed by ordinary IAM least privilege — S3
denies same-account access by default unless an identity policy allows it,
public access is blocked, and the bucket is CMK-encrypted.

Lifecycle:

* 30-day transition to ``STANDARD_IA``
* 90-day expiration (executions are ephemeral)
* ``webhooks/`` expires at the webhooks ``delivery_retention_days``. S3 applies the
  earlier of two matching expiry rules, so that setting may not exceed the bucket-wide
  one; the construct rejects a config where it does.
* ``prompts/`` expires at ``cost_retention.invocations_warm_total_days``, the TTL of the
  execution records that point at it, under the same ceiling.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class RuntimeDataBucketProps:
    """Properties for :class:`RuntimeDataBucket`.

    Attributes:
        environment: Deployment environment (e.g. ``"dev"``, ``"staging"``, ``"prod"``).
        resource_prefix: Resource prefix (e.g., "ml2").
        kms_key: Customer-managed KMS key used for SSE-KMS on the bucket.
        removal_policy: Removal policy for the bucket. Defaults to ``DESTROY``.
    """

    environment: str
    resource_prefix: str
    kms_key: kms.IKey
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Days an execution's data survives. Sourced from
    #: ``infrastructure.s3.working_artifact_expiration_days`` so pipeline data, agent runs
    #: and generated media share one number; ``None`` keeps the built-in default.
    expiration_days: int | None = None
    #: ``webhooks.delivery_retention_days``. ``None`` when the Webhooks service is off,
    #: which leaves ``webhooks/`` to the bucket-wide rule.
    webhook_retention_days: int | None = None
    #: ``cost_retention.invocations_warm_total_days``. ``None`` leaves ``prompts/`` to the
    #: bucket-wide rule.
    prompt_payload_retention_days: int | None = None


class RuntimeDataBucket(Construct):
    """Shared S3 bucket for runtime data.

    Creates a tenant-isolated S3 bucket whose pipeline objects live under the
    execution-scoped prefix::

        executions/{tenant_id}/{pipeline_id}/{execution_id}/

    A bucket policy (see :meth:`_attach_tenant_isolation_policy`) confines
    principals that carry a ``TenantId`` principal tag to object keys under
    ``executions/${aws:PrincipalTag/TenantId}/`` (plus the read-only system
    artifact prefixes).

    SSM Parameters published:

    * ``{resource_prefix}/{environment}/runtime-data/bucket-name``
    * ``{resource_prefix}/{environment}/runtime-data/bucket-arn``
    """

    #: Root prefix for all execution-scoped objects.
    EXECUTIONS_PREFIX = "executions/"

    #: Agent run content (``agent-runs/{tenant}/{run}/...``). The only non-pipeline prefix a
    #: tenant-tagged principal may reach, and only under its own tenant.
    AGENT_RUNS_PREFIX = "agent-runs/"

    #: Webhook bodies (``webhooks/{tenant}/{endpoint}/...``), encrypted with the Webhooks
    #: service's own key. Left out of the tenant-tag carve-outs: no tenant-tagged role
    #: reads them.
    WEBHOOKS_PREFIX = "webhooks/"

    #: Prompt execution payloads (``prompts/{tenant}/{prompt}/{execution}.json``). Left out
    #: of the tenant-tag carve-outs like ``models/``: only the Prompts and Models service
    #: roles (untagged) reach it, and a ``TenantId``-tagged pipeline role is denied.
    PROMPTS_PREFIX = "prompts/"

    #: Activity export files (``activity-exports/{tenant}/{job_id}.{csv,ndjson}``),
    #: written by the audit domain's export worker and presign-read by its API.
    #: Left out of the tenant-tag carve-outs: no tenant-tagged role reads them.
    ACTIVITY_EXPORTS_PREFIX = "activity-exports/"

    #: Days an export file survives — the export job's advertised download window.
    ACTIVITY_EXPORTS_EXPIRATION_DAYS = 7

    #: Days before objects transition to Infrequent Access storage class.
    TRANSITION_TO_IA_DAYS = 30

    #: Days before objects expire (executions are ephemeral).
    #:
    #: The fallback when no configured value is supplied. The authoritative value
    #: is ``infrastructure.s3.working_artifact_expiration_days``, which generated
    #: media shares so the two cannot drift.
    #:
    #: **Pipeline-state coupling.** Documents over 128 KiB overflow to
    #: ``pipeline-state/{tenant}/{pipeline}/`` here, under this same lifecycle rule
    #: (spec pipeline-state-live-entities). Pipeline validation therefore reads
    #: this value (``PIPELINE_DATA_EXPIRATION_DAYS`` on the pipelines Lambdas) and
    #: refuses a state scope that may overflow with a TTL above ``expiration - 7``
    #: days. Lowering the expiration takes effect for a pipeline when it is
    #: redeployed; a deployed scope whose ``ttlDays + 7`` exceeds the new value
    #: must be redeployed (or lowered) before its overflow objects can expire early.
    EXPIRATION_DAYS = 90

    #: Days before an unclaimed async-job completion buffer expires.
    #:
    #: Short because the buffer exists only to bridge a race of seconds: the wait
    #: node checks it as it starts. A week is generous room to inspect one while
    #: debugging a completion that went missing.
    COMPLETION_BUFFER_EXPIRATION_DAYS = 7

    #: Object tag marking a working copy a node made only to feed one job, and its lifetime.
    #:
    #: Node roles may tag objects in this bucket but not delete them, so a node cannot clean
    #: up after itself. mediaconvert-submit 2.8.2 tags its repaired copy of a source (the full
    #: size of the original, 6 GB for an hour of 1080p) with this; without the rule it would
    #: live the bucket's 90 days. Two days outlives any MediaConvert job and its retries.
    #: Must match ``TRANSIENT_TAG`` in mediaconvert-submit's ``bitstream_repair.py``.
    TRANSIENT_TAG_KEY = "medialake:transient"
    TRANSIENT_TAG_VALUE = "true"
    TRANSIENT_EXPIRATION_DAYS = 2

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: RuntimeDataBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        expiration_days = props.expiration_days or self.EXPIRATION_DAYS
        retention = props.webhook_retention_days
        if retention is not None and retention > expiration_days:
            raise ValueError(
                f"webhooks.delivery_retention_days ({retention}) must not exceed "
                f"infrastructure.s3.working_artifact_expiration_days ({expiration_days}): "
                "webhook bodies live in the runtime-data bucket, whose bucket-wide rule "
                "would delete them first. Lower delivery_retention_days or raise "
                "working_artifact_expiration_days."
            )

        payload_days = props.prompt_payload_retention_days
        if payload_days is not None and payload_days > expiration_days:
            raise ValueError(
                f"cost_retention.invocations_warm_total_days ({payload_days}) must not exceed "
                f"infrastructure.s3.working_artifact_expiration_days ({expiration_days}): "
                "prompt payloads live in the runtime-data bucket, whose bucket-wide rule "
                "would delete them before the execution records that point at them. Lower "
                "invocations_warm_total_days or raise working_artifact_expiration_days."
            )
        prompt_rules = (
            [
                s3.LifecycleRule(
                    id="ExpirePromptPayloads",
                    enabled=True,
                    prefix=self.PROMPTS_PREFIX,
                    expiration=Duration.days(payload_days),
                )
            ]
            if payload_days is not None
            else []
        )

        webhook_rules = (
            [
                s3.LifecycleRule(
                    id="ExpireWebhookBodies",
                    enabled=True,
                    prefix=self.WEBHOOKS_PREFIX,
                    expiration=Duration.days(retention),
                )
            ]
            if retention is not None
            else []
        )

        self._bucket = s3.Bucket(
            self,
            "RuntimeDataBucket",
            bucket_name=ResourceNames.bucket_name(
                "runtime-data",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=props.kms_key,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="PipelineExecutionLifecycle",
                    enabled=True,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INFREQUENT_ACCESS,
                            transition_after=Duration.days(self.TRANSITION_TO_IA_DAYS),
                        ),
                    ],
                    expiration=Duration.days(expiration_days),
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                s3.LifecycleRule(
                    # The async-job completion router buffers a completion event
                    # here when it arrives before the wait node has registered its
                    # pending_jobs row (`completion-buffer/{tenant}/{source}/{job}.json`).
                    # The wait node checks the buffer within seconds of starting, so
                    # anything still present days later was never going to be
                    # claimed — an event for a job that no execution was waiting on.
                    #
                    # Nothing deleted those, for ANY event source, so they
                    # accumulated indefinitely. Expiring them is what makes it safe
                    # for the Models Service to publish ModelJobCompleted for every
                    # async job rather than only for pipeline-originated ones: an
                    # unmatched event now costs a short-lived object instead of a
                    # permanent one.
                    id="ExpireAsyncJobCompletionBuffer",
                    enabled=True,
                    prefix="completion-buffer/",
                    expiration=Duration.days(self.COMPLETION_BUFFER_EXPIRATION_DAYS),
                ),
                s3.LifecycleRule(
                    id="ExpireTransientWorkingCopies",
                    enabled=True,
                    tag_filters={self.TRANSIENT_TAG_KEY: self.TRANSIENT_TAG_VALUE},
                    expiration=Duration.days(self.TRANSIENT_EXPIRATION_DAYS),
                ),
                s3.LifecycleRule(
                    # Activity export files (audit domain). Seven days matches the
                    # export JOB record's DynamoDB TTL, so file and job age out
                    # together; the API presigns downloads only for a job the
                    # table still answers for. Neither expiry is exact-to-the-hour
                    # (DynamoDB TTL and S3 lifecycle both lag), which is fine —
                    # an orphan on either side is unreachable or already 404s.
                    id="ExpireActivityExports",
                    enabled=True,
                    prefix=self.ACTIVITY_EXPORTS_PREFIX,
                    expiration=Duration.days(self.ACTIVITY_EXPORTS_EXPIRATION_DAYS),
                ),
                *webhook_rules,
                *prompt_rules,
            ],
            # Generated media is played in the browser, and the player fetches it
            # with XHR rather than handing the URL to an <audio>/<video> element -
            # it needs the byte length before it can issue range requests. Without
            # CORS S3 answers 206 and the BROWSER discards it, so the console shows
            # a successful response and a failed player.
            #
            # `*` rather than the UI origin: CORS is not the access control here.
            # Reading an object requires a presigned signature that expires in 15
            # minutes, and the object itself is gone after the working-artifact
            # expiry; the header only decides whether a page may read a response it
            # already had a valid URL for. Naming a single origin would also break local
            # development, which runs the UI on localhost - the same reason the REST API
            # allows localhost origins outside prod.
            cors=[
                s3.CorsRule(
                    allowed_methods=[s3.HttpMethods.GET, s3.HttpMethods.HEAD],
                    allowed_origins=["*"],
                    # `Range` has to be allowed for seeking to work at all.
                    allowed_headers=["*"],
                    # A player cannot seek without reading these back: it derives
                    # duration from Content-Range/Content-Length and only issues
                    # range requests when Accept-Ranges says it may.
                    exposed_headers=[
                        "Content-Range",
                        "Content-Length",
                        "Accept-Ranges",
                        "Content-Type",
                        "ETag",
                    ],
                    max_age=3000,
                ),
            ],
        )

        self._attach_tenant_isolation_policy()
        self._create_ssm_parameters()

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------

    def _attach_tenant_isolation_policy(self) -> None:
        """Attach the tenant-isolation policy for tagged principals.

        Applies to tenant-scoped principals: a principal
        tagged ``TenantId=t1`` can only read or write objects whose key
        begins with ``executions/t1/`` (system artifact prefixes
        ``pipeline-nodes/`` and ``pipeline-trigger/`` remain accessible),
        and can only list with a prefix under that tenant path. Note that
        ``aws:PrincipalTag`` surfaces both IAM role tags and session tags,
        so any role tagged ``TenantId`` (e.g. satellite-provisioned
        pipeline roles) is confined by these statements.

        Principals **without** a ``TenantId`` tag are deliberately NOT
        denied here. Untagged access is governed by ordinary IAM least
        privilege: same-account principals have no access without an
        identity-policy allow, public access is blocked, and the CMK key
        policy gates decryption. A previous revision denied all untagged
        principals behind a role-name-glob exemption whitelist; that
        blocked operators, the CDK deploy principal, presigned URLs signed
        by service Lambdas, and every new system component by default, and
        silently broke once when CloudFormation truncated a role name.
        Per-tenant scoping for the (untagged) per-pipeline execution roles
        lives in their identity policy instead — see
        ``_apply_pipeline_role_policies`` in
        ``backend/src/pipelines/infra/provisioner.py``.

        S3 rejects policies that pair the ``s3:prefix`` condition key with
        object-level actions (``s3:GetObject``, ``s3:PutObject``, etc.) or
        that combine bucket-level listing actions with object-level
        tag-based scoping. To satisfy the S3 policy engine this construct
        emits two separate DENY statements:

        * **DenyCrossTenantObjectAccess** — object-level DENY scoped via
          ``NotResource`` containing the ``aws:PrincipalTag/TenantId``
          placeholder plus the system artifact prefixes. ``Action`` is
          restricted to the object-level allowlist.
        * **DenyCrossTenantListBucket** — bucket-level DENY for
          ``s3:ListBucket`` on the bucket ARN, scoping prefixes with the
          ``s3:prefix`` condition key (the only valid way to scope
          ``s3:ListBucket``).
        """
        bucket_arn = self._bucket.bucket_arn
        tenant_object_arn = f"{bucket_arn}/{self.EXECUTIONS_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        tenant_list_prefix = f"{self.EXECUTIONS_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        # The async-job early-arrival buffer is tenant-scoped the same way
        # (``completion-buffer/{tenant}/{source}/{job}.json``): the wait node READS it at
        # registration (``node_middleware.async_wait._check_buffered_completion``) under
        # its TenantId-tagged pipeline role, and S3 decides a missing key's 404-vs-403 by
        # the caller's ListBucket right. With the prefix outside these carve-outs the
        # explicit deny turned every "no buffer yet" into AccessDenied, which the
        # buffer-read fix now raises — and every wait-for-async-job step failed at registration.
        buffer_object_arn = f"{bucket_arn}/completion-buffer/${{aws:PrincipalTag/TenantId}}/*"
        buffer_list_prefix = "completion-buffer/${aws:PrincipalTag/TenantId}/*"

        # System artifact prefixes written by the PipelineNodeBuild /
        # PipelineTriggerBuild CodeBuild projects and read at deploy time.
        # Tagged (tenant-scoped) principals may still need to read node
        # artifacts, so they are carved out of the cross-tenant deny.
        pipeline_nodes_arn = f"{bucket_arn}/pipeline-nodes/*"
        pipeline_trigger_arn = f"{bucket_arn}/pipeline-trigger/*"

        # Pipeline-state overflow bodies (spec pipeline-state-live-entities):
        # ``pipeline-state/{tenant}/{pipeline}/…``, read and written by the owning
        # pipeline's TenantId-tagged role. This carve-out keeps the per-TENANT control
        # here; the role's own inline statement narrows it to one pipeline's prefix.
        # The ListBucket carve-out is what makes a missing body a NoSuchKey (404) for
        # that role instead of an AccessDenied.
        state_object_arn = f"{bucket_arn}/pipeline-state/${{aws:PrincipalTag/TenantId}}/*"
        state_list_prefix = "pipeline-state/${aws:PrincipalTag/TenantId}/*"

        # Run artifacts (``node_middleware.artifact_io``):
        # ``tenants/{tenant}/runs/{run}/artifacts/{stage}/…``, written and read by a node
        # under its TenantId-tagged pipeline role, whose identity policy already allows
        # ``tenants/{tenant}/*`` (``provisioner.TENANTS_PREFIX``). Without this carve-out
        # the explicit deny refused every artifact write, so ``voice-embed`` failed with
        # AccessDenied on a live hour's first voiceprint run.
        runs_object_arn = f"{bucket_arn}/tenants/${{aws:PrincipalTag/TenantId}}/runs/*"
        runs_list_prefix = "tenants/${aws:PrincipalTag/TenantId}/runs/*"

        # Agent run content (``agent-runs/{tenant}/{run}/...``): a tenant-tagged principal
        # reaches only its own tenant's runs. ``models/`` and ``webhooks/`` get no
        # carve-out at all, so a TenantId-tagged principal is denied there.
        agent_runs_object_arn = (
            f"{bucket_arn}/{self.AGENT_RUNS_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        )
        agent_runs_list_prefix = f"{self.AGENT_RUNS_PREFIX}${{aws:PrincipalTag/TenantId}}/*"

        # Statement A — object-level scoping via NotResource.
        #
        # ``Action`` is restricted to the object-level allowlist. Pairing
        # the tenant-tag ``NotResource`` with bucket-level actions (such as
        # ``s3:ListBucket``) would be rejected by S3.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantObjectAccess",
                effect=iam.Effect.DENY,
                actions=[
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:GetObjectTagging",
                    "s3:PutObjectTagging",
                    "s3:AbortMultipartUpload",
                    "s3:RestoreObject",
                ],
                not_resources=[
                    tenant_object_arn,
                    buffer_object_arn,
                    pipeline_nodes_arn,
                    pipeline_trigger_arn,
                    state_object_arn,
                    runs_object_arn,
                    agent_runs_object_arn,
                ],
                principals=[iam.AnyPrincipal()],
                conditions={
                    "Null": {"aws:PrincipalTag/TenantId": "false"},
                },
            )
        )

        # Statement B — bucket-level list scoping via s3:prefix.
        #
        # ``s3:ListBucket`` must target the bucket ARN (no ``/*`` suffix),
        # and the only valid way to scope listing by prefix is the
        # ``s3:prefix`` condition key.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantListBucket",
                effect=iam.Effect.DENY,
                actions=["s3:ListBucket"],
                resources=[bucket_arn],
                principals=[iam.AnyPrincipal()],
                conditions={
                    "Null": {"aws:PrincipalTag/TenantId": "false"},
                    "StringNotLike": {
                        "s3:prefix": [
                            tenant_list_prefix,
                            buffer_list_prefix,
                            state_list_prefix,
                            runs_list_prefix,
                            agent_runs_list_prefix,
                        ]
                    },
                },
            )
        )

    # ------------------------------------------------------------------
    # SSM
    # ------------------------------------------------------------------

    def _create_ssm_parameters(self) -> None:
        """Publish the bucket name and ARN to SSM for cross-stack lookup."""
        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.runtime_data_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake runtime data bucket name",
        )
        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.runtime_data_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake runtime data bucket ARN",
        )

    # ------------------------------------------------------------------
    # Public properties
    # ------------------------------------------------------------------

    @property
    def bucket(self) -> s3.IBucket:
        """The underlying S3 bucket."""
        return self._bucket

    @property
    def bucket_name(self) -> str:
        """Physical name of the bucket."""
        return self._bucket.bucket_name

    @property
    def bucket_arn(self) -> str:
        """ARN of the bucket."""
        return self._bucket.bucket_arn

    # ------------------------------------------------------------------
    # Cross-stack lookup
    # ------------------------------------------------------------------

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> s3.IBucket:
        """Look up the runtime-data bucket using deterministic naming.

        Uses the same name composition as the construct itself rather than a
        round-trip through SSM, which avoids taking a deployment-time
        dependency on the SSM parameter for consumers that only need an
        ``IBucket`` reference.

        Args:
            scope: CDK scope.
            construct_id: Construct ID for the imported bucket.
            environment: Deployment environment.
            resource_prefix: Resource prefix (e.g., "ml2").

        Returns:
            An :class:`aws_cdk.aws_s3.IBucket` reference to the bucket.
        """
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "runtime-data",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(scope, construct_id, bucket_name)
