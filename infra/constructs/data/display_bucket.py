"""Display S3 bucket — the managed home for curated presentation art.

This module provides the :class:`DisplayBucket` CDK construct: the managed bucket
that holds **presentation art** — entity key art, collection cover art — as
distinct from both the customer's source media (which lives in a connector) and
the derived Representations of an asset (which live in the Derived bucket).

Why a separate bucket rather than reusing Derived:

* A display object is **not** part of the asset model. It is never registered as
  an Asset / Representation / Location, so
  ``assets/workers/index_assets/logic.py::_extract_thumbnail_path`` never sees it
  and it can never surface in asset search, collection membership or an asset
  count. That exclusion is *structural* — there is no filter anywhere to keep in
  sync. Putting curated art in Derived would place it one mistaken registration
  away from becoming a searchable asset.
* Derived keys are **identity-addressed** (the representation version lives in
  the path). Display keys are **content-addressed** (the content hash is the
  filename), which is what makes re-cropping a piece of art an instant cache miss
  with no CloudFront invalidation.

Delivery & isolation mirror the Derived bucket:

* **Reads** go through the CloudFront media plane at ``/media/display/*`` (OAC +
  tenant-scoped signed cookie). The existing cookie policy already covers this
  bucket: it is scoped to ``/media/*/tenant/{tenantId}/*``, and the ``kind``
  segment is a wildcard. The OAC read grant is attached by the owning stack via
  :meth:`DisplayBucket.grant_cloudfront_oac_read`, not here.
* **Writes** are tenant-isolated by the same principal-tag policy as Derived
  (the ``pipeline-data`` pattern), keyed on the ``tenant/`` prefix.

Storage class: **S3 Standard, deliberately NOT Intelligent-Tiering.** Derived
transitions to Intelligent-Tiering on day 0, and copying that here would be a
straight loss: presentation art objects are small (capped at 2 MiB, typically far
less), IT never auto-tiers an object below 128 KiB, and IT charges a
per-object monitoring fee regardless. Many small objects under IT costs more than
the same objects in Standard and saves nothing.

"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import S3, ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class DisplayBucketProps:
    """Properties for :class:`DisplayBucket`.

    Attributes:
        environment: Deployment environment (e.g. ``"dev"``).
        resource_prefix: Resource prefix (e.g. ``"ml2"``).
        removal_policy: Bucket removal policy. Defaults to ``DESTROY``.
        superseded_expiration_days: Days a superseded (replaced or merged-away)
            object is retained before the tag-filtered lifecycle rule expires it.
            This window is both the cleanup mechanism and the recovery window;
            see :class:`constants.S3.DisplayArt`. Defaults to the
            ``display_orphan_expiration_days`` media-delivery default.
        extra_denied_writer_role_arn_patterns: Additional role-ARN patterns
            forbidden from writing here, beyond the per-pipeline execution role.
            Use for any principal that holds broad ``s3:PutObject`` for unrelated
            reasons; see :meth:`_attach_tenant_write_isolation_policy` for why this
            is a denylist rather than an allowlist.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    superseded_expiration_days: int = S3.DisplayArt.SUPERSEDED_EXPIRATION_DAYS
    extra_denied_writer_role_arn_patterns: tuple[str, ...] = field(default_factory=tuple)


class DisplayBucket(Construct):
    """Managed bucket for curated presentation art (CloudFront-served).

    Object keys are **tenant-first and content-addressed** (see
    ``S3.KeyLayouts.display_key``)::

        tenant/{tenantId}/{ownerType}/{ownerId}/{slot}/{contentHash}.{ext}

    SSM parameters published:

    * ``/{resource_prefix}/{environment}/media/display-bucket-name``
    * ``/{resource_prefix}/{environment}/media/display-bucket-arn``
    """

    #: Tenant-first root prefix for all managed display objects.
    TENANT_PREFIX = "tenant/"

    #: Object-level WRITE actions scoped by the tenant-isolation policy.
    #: Reads (``s3:GetObject``) are intentionally excluded — they are gated by
    #: the CloudFront OAC + signed cookie, not the bucket policy. Denying reads
    #: here would block the OAC service principal, which carries no
    #: ``TenantId`` tag.
    #:
    #: The tagging actions are load-bearing rather than incidental: the supersede
    #: flow tags an object so the lifecycle rule can reclaim it, and clears that
    #: tag if the same content is chosen again before it expires.
    _WRITE_ACTIONS = (
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:PutObjectTagging",
        "s3:DeleteObjectTagging",
        "s3:AbortMultipartUpload",
    )

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: DisplayBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "DisplayBucket",
            bucket_name=ResourceNames.bucket_name(
                "display",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            # SSE-S3 (not KMS) for the same reason as the Derived bucket: the
            # CloudFront OAC service principal reads objects directly, and SSE-KMS
            # would need a cross-stack kms:Decrypt grant on the shared core key —
            # coupling CoreStack to the media feature and risking a dependency
            # cycle. BLOCK_ALL + OAC + signed cookie are the read controls.
            encryption=s3.BucketEncryption.S3_MANAGED,
            # Versioning off: the content hash IS the version. Replacing art
            # writes a new key, so there is never a second version of one key to
            # keep, and an S3 version would be a second thing to expire.
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="ExpireSupersededDisplayArt",
                    enabled=True,
                    # Tag-filtered, NOT prefix- or age-filtered. Content-addressed
                    # keys carry no age or generation information, and an object's
                    # key cannot tell us whether it is still referenced — so a
                    # plain expiry rule would delete art that is currently on
                    # screen. The owning service tags an object at the moment it
                    # stops being referenced; only then does the clock start.
                    tag_filters={
                        S3.DisplayArt.SUPERSEDED_TAG_KEY: S3.DisplayArt.SUPERSEDED_TAG_VALUE,
                    },
                    expiration=Duration.days(props.superseded_expiration_days),
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
            ],
        )

        self._attach_tenant_write_isolation_policy()
        self._create_ssm_parameters()

    # ------------------------------------------------------------------
    # Policy — tenant WRITE isolation (writes only)
    # ------------------------------------------------------------------

    def _attach_tenant_write_isolation_policy(self) -> None:
        """Deny cross-tenant and pipeline-role **writes** (reads are OAC-gated).

        Two DENY statements, object-level write actions only. Object **reads** are
        deliberately not denied: the only read path is the CloudFront OAC service
        principal, which carries no ``TenantId`` tag, so denying reads here would
        break every image.

        * **DenyCrossTenantDisplayWrite** — a principal that carries
          ``TenantId=t1`` may only write under ``tenant/t1/``. This is the
          pattern and it covers any future per-tenant writer.

        * **DenyPipelineRoleDisplayWrite** — the per-pipeline execution role may
          not write here **at all**.

        That second statement is the one that matters, and it is worth being
        precise about why it is shaped as a denylist rather than the allowlist the
        Derived bucket uses.

        The threat is concrete: ``PipelineExecutionPolicy`` grants each
        per-pipeline role ``s3:PutObject`` on ``NotResource = [pipeline-data
        bucket]`` — every other bucket in the account, at arbitrary keys, because
        connector and derived buckets hold user media at keys that cannot be
        path-scoped (``pipelines/infra/provisioner.py::_build_s3_data_statements``).
        A new bucket in this account is therefore writable by every pipeline role
        the moment it exists, including into another tenant's prefix.

        Derived answers that with an allowlist: deny every untagged writer EXCEPT
        named system roles. That works there because its writers ARE those named
        roles. It cannot work here, for two reasons:

        1. The writers are the entities and collections **API** Lambdas, which
           serve every tenant from one role and therefore cannot carry a
           per-tenant ``TenantId`` tag — so the "untagged" deny would refuse the
           legitimate writer.
        2. The entities API runs on its own role (``{prefix}-{env}-entities-api-role``),
           created in EntityServiceStack after this bucket. An allowlist of writer
           role names would have to grow with every API role that writes art, and a
           missed one would silently lose its writes.

        So instead of enumerating who may write, this denies the one principal
        family that has accidental broad access. Legitimate writers are granted
        explicitly through :meth:`grant_tenant_art_write` and confine themselves
        to ``tenant/{tenantId}/`` by construction — the key is built from the
        authenticated request context in ``shared_utilities.display_art``, never
        from anything a caller sends.

        A pipeline that needs to set an entity's art is not blocked by this: it
        calls the entities API with SigV4, exactly as ``resolve-entity-location``
        already calls ``PUT /entities/{id}/location``. Keeping the bytes behind one
        API is why there is a single place enforcing format, size and metadata
        policy at all.
        """
        bucket_arn = self._bucket.bucket_arn
        stack = Stack.of(self)
        tenant_object_arn = f"{bucket_arn}/{self.TENANT_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        pipeline_role_arn = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{self._props.resource_prefix}-{self._props.environment}-pipe-role-*"
        )
        denied_writer_arns = [
            pipeline_role_arn,
            *self._props.extra_denied_writer_role_arn_patterns,
        ]

        # Statement A — cross-tenant write deny (applies only when a TenantId
        # tag IS present): a tagged writer may only write under its own prefix.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantDisplayWrite",
                effect=iam.Effect.DENY,
                actions=list(self._WRITE_ACTIONS),
                not_resources=[tenant_object_arn],
                principals=[iam.AnyPrincipal()],
                conditions={"Null": {"aws:PrincipalTag/TenantId": "false"}},
            )
        )

        # Statement B — pipeline roles have broad PutObject on every bucket but
        # pipeline-data; keep them out of presentation art entirely.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyPipelineRoleDisplayWrite",
                effect=iam.Effect.DENY,
                actions=list(self._WRITE_ACTIONS),
                resources=[f"{bucket_arn}/*"],
                principals=[iam.AnyPrincipal()],
                conditions={"ArnLike": {"aws:PrincipalArn": denied_writer_arns}},
            )
        )

    def grant_cloudfront_oac_read(self, distribution_arn: str) -> None:
        """Allow a CloudFront distribution's OAC to read objects (scoped via SourceArn).

        Called from the owning stack with a CloudFront distribution ARN, which may
        be an exact ARN or an account-scoped pattern
        (``arn:aws:cloudfront::<account>:distribution/*``); the condition uses
        ``ArnLike`` so either form matches. The data plane passes the
        account-scoped pattern for the same reason as the Derived bucket: the
        distribution is created later by the UI stack, so pinning its id here
        would need a deploy-time SSM read that fails on a new account and cannot
        be ordered without a dependency cycle.
        """
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowCloudFrontOACRead",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("cloudfront.amazonaws.com")],
                actions=["s3:GetObject"],
                resources=[f"{self._bucket.bucket_arn}/*"],
                conditions={"ArnLike": {"AWS:SourceArn": distribution_arn}},
            )
        )

    def grant_tenant_art_write(self, grantee: iam.IGrantable) -> None:
        """Grant an owning service's role write access to presentation art.

        Grants ``PutObject`` (store new art), ``PutObjectTagging`` /
        ``GetObjectTagging`` / ``DeleteObjectTagging`` (mark an object superseded,
        and clear that mark when the same content is re-selected inside the
        retention window) and ``DeleteObject``. ``GetObject`` is included so a
        service can verify what it stored; normal reads are served by CloudFront.

        Not key-scoped, and that is deliberate rather than an oversight: the
        grantee is a multi-tenant API Lambda, so there is no single tenant prefix
        to scope an IAM policy to. Tenant confinement comes from the key being
        derived from the authenticated request context in
        ``shared_utilities.display_art`` — never from a path parameter or body
        field, and with the owner-id segment validated against traversal. The
        bucket policy's job here is to keep principals with accidental broad
        access (pipeline roles) out entirely, not to re-derive the tenant.
        """
        self._bucket.grant_read_write(grantee)
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=["s3:PutObjectTagging", "s3:GetObjectTagging", "s3:DeleteObjectTagging"],
            resource_arns=[f"{self._bucket.bucket_arn}/*"],
            scope=self,
        )

    # ------------------------------------------------------------------
    # SSM
    # ------------------------------------------------------------------

    def _create_ssm_parameters(self) -> None:
        """Publish the bucket name and ARN to SSM for cross-stack lookup."""
        ssm.StringParameter(
            self,
            "DisplayBucketNameParameter",
            parameter_name=SSMPaths.display_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake display (presentation art) bucket name",
        )
        ssm.StringParameter(
            self,
            "DisplayBucketArnParameter",
            parameter_name=SSMPaths.display_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake display (presentation art) bucket ARN",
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
        """Reference the Display bucket by deterministic name (no SSM round-trip)."""
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "display",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(scope, construct_id, bucket_name)
