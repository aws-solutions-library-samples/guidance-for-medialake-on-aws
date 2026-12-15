"""Derived media S3 bucket — the managed home for proxies, thumbnails, sprites.

This module provides the :class:`DerivedBucket` CDK construct: the managed
bucket that holds the **derived Representations** of assets (viewing-proxy
MP4s, thumbnails/posters, frame sequences, sprites). The **source original**
stays in its connector; only derivatives live here.

Delivery & isolation:

* **Reads** go through the CloudFront media plane (OAC + tenant-scoped signed
  cookie/URL). The OAC read grant is attached by the ``MediaDelivery`` edge
  construct, *not* here. The tenant-isolation policy below therefore scopes
  **writes only** — denying object *reads* in the bucket policy would block the
  CloudFront OAC service principal (which carries no ``TenantId`` tag).
* **Writes** are tenant-isolated by an IAM principal-tag bucket policy (the
  ``runtime-data`` pattern) keyed on the ``tenant/`` prefix.

Storage class: **S3 Intelligent-Tiering, automatic tiers only** (Frequent ↔
Infrequent — both millisecond access). Archive tiers are deliberately *not*
configured, because their restore latency would break instant playback.

"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class DerivedBucketProps:
    """Properties for :class:`DerivedBucket`.

    Attributes:
        environment: Deployment environment (e.g. ``"dev"``).
        resource_prefix: Resource prefix (e.g. ``"ml2"``).
        kms_key: Customer-managed KMS key for SSE-KMS.
        removal_policy: Bucket removal policy. Defaults to ``DESTROY``.
        extra_writer_role_arn_patterns: Additional system writer-role ARN
            patterns exempt from the untagged-write deny (e.g. the MediaConvert
            output role). These principals write under the
            correct ``tenant/{t}/`` path by construction and cannot carry a
            ``TenantId`` session tag.
    """

    environment: str
    resource_prefix: str
    # Reserved for future SSE-KMS. The Derived bucket currently uses SSE-S3 so the
    # CloudFront OAC service principal can read objects without a cross-stack
    # kms:Decrypt grant on the shared core key (which would couple CoreStack to
    # the media feature and risk a circular dependency). Source masters keep their
    # own encryption in their connectors; derivatives are encrypted at rest here.
    kms_key: kms.IKey | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    extra_writer_role_arn_patterns: tuple[str, ...] = field(default_factory=tuple)


class DerivedBucket(Construct):
    """Managed bucket for derived asset Representations (CloudFront-served).

    Object keys are **tenant-first, identity-addressed** (see
    ``S3.KeyLayouts``)::

        tenant/{tenantId}/assets/{assetId}/representations/{repId}/v{n}/proxy.mp4

    SSM parameters published:

    * ``/{resource_prefix}/{environment}/media/derived-bucket-name``
    * ``/{resource_prefix}/{environment}/media/derived-bucket-arn``
    """

    #: Tenant-first root prefix for all managed derived objects.
    TENANT_PREFIX = "tenant/"

    #: Per-tenant root of face crops (pipeline candidates, live hour crops, registry and
    #: enrollment copies), written by pipeline roles and the entities API role.
    FACE_CROP_PREFIX = "tenants/"

    #: Object-level WRITE actions scoped by the tenant-isolation policy.
    #: Reads (``s3:GetObject``) are intentionally excluded — they are gated by
    #: the CloudFront OAC + signed cookie/URL, not the bucket policy.
    _WRITE_ACTIONS = (
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:PutObjectTagging",
        "s3:AbortMultipartUpload",
        "s3:RestoreObject",
    )

    #: Object tag a producer puts on a managed copy it has published but nothing has
    #: registered yet; cleared by the registration. Mirrored by
    #: ``medialake_node_core.s3_helpers.PENDING_TAG_KEY`` — change both together.
    PENDING_TAG_KEY = "medialake:pending"
    PENDING_TAG_VALUE = "true"
    #: How long an unregistered managed file survives before the lifecycle deletes it.
    PENDING_EXPIRY_DAYS = 7

    #: Object tag on a managed copy that is short-lived by design (person-faces):
    #: a live hour's full-frame ``faces`` filmstrip size and the live face crops cut from
    #: it. Unlike the pending tag, a registration does not clear it. Mirrored by
    #: ``medialake_node_core.s3_helpers.EPHEMERAL_TAG_KEY`` — change both together.
    EPHEMERAL_TAG_KEY = "medialake:retention"
    EPHEMERAL_TAG_VALUE = "ephemeral"
    #: How long an ephemeral managed file survives, registered or not.
    EPHEMERAL_EXPIRY_DAYS = 7

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: DerivedBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "DerivedBucket",
            bucket_name=ResourceNames.bucket_name(
                "derived",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            # SSE-S3 (not KMS) so the CloudFront OAC reads transparently — see
            # DerivedBucketProps.kms_key. BLOCK_ALL + OAC + signed cookie/URL are
            # the read controls; encryption-at-rest is satisfied by SSE-S3.
            encryption=s3.BucketEncryption.S3_MANAGED,
            # Versioning off: the version lives in the key (v{n}), so a new
            # representation version is a new key — an instant cache miss.
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="DerivedIntelligentTiering",
                    enabled=True,
                    # Move to Intelligent-Tiering at day 0. Automatic tiers only
                    # (Frequent ↔ Infrequent, both ms access); no archive tiers
                    # are configured, so playback latency is never penalised.
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(0),
                        ),
                    ],
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                # Orphaned derivatives (news-persona decomposition, story B-8). A
                # producer node publishes its file here BEFORE the downstream
                # representation-register step runs; if the run dies in between, the
                # bytes are never referenced by the catalog and nothing would ever
                # delete them. publish_managed_file tags every managed copy
                # `medialake:pending=true` and a successful registration clears the
                # tag, so this rule reaches only objects that were never registered.
                # A tag-filtered expiration is the whole sweeper: no scan, no Lambda.
                # Committed derivatives (tag cleared) are permanent, as before.
                s3.LifecycleRule(
                    id="ExpireUnregisteredManagedFiles",
                    enabled=True,
                    tag_filters={self.PENDING_TAG_KEY: self.PENDING_TAG_VALUE},
                    expiration=Duration.days(self.PENDING_EXPIRY_DAYS),
                ),
                # Ephemeral frames (person-faces). A live hour's 1280 px `faces`
                # filmstrip frames and the face crops cut from them exist only so the
                # hour pipeline can detect and cluster faces while the hour is open
                # (about 1,800 frames, 150-250 MB per source-hour). The producer tags
                # them `medialake:retention=ephemeral`; clearing the pending tag keeps
                # this one, so this rule deletes them 7 days after creation whether or
                # not the window registered. The registry copies the crops it keeps.
                s3.LifecycleRule(
                    id="ExpireEphemeralFrames",
                    enabled=True,
                    tag_filters={self.EPHEMERAL_TAG_KEY: self.EPHEMERAL_TAG_VALUE},
                    expiration=Duration.days(self.EPHEMERAL_EXPIRY_DAYS),
                ),
            ],
        )

        self._attach_tenant_write_isolation_policy()
        self._create_ssm_parameters()

    # ------------------------------------------------------------------
    # Policy — tenant WRITE isolation (writes only)
    # ------------------------------------------------------------------

    def _attach_tenant_write_isolation_policy(self) -> None:
        """Deny cross-tenant + untagged **writes** (reads are OAC-gated).

        Two DENY statements (object-level WRITE actions only):

        * **DenyCrossTenantDerivedWrite** — a tagged principal
          (``TenantId=t1``) may only write under ``tenant/t1/`` or ``tenants/t1/``
          (scoped via ``NotResource`` with the ``aws:PrincipalTag/TenantId``
          placeholder). ``tenants/{t}/`` is the face-crop root: pipeline nodes
          publish crops under ``tenants/{t}/faces/`` because it is the prefix
          ``POST /media/sign-url`` signs without a representation row, and the
          entities registry accepts crops only there. Without it every tagged
          pipeline role was denied its own tenant's crops.
        * **DenyUntaggedDerivedWrite** — an untagged principal may not write at
          all, except the exempt system writers (CDK auto-delete role, the
          per-pipeline execution role, the entities API role, the asset service's
          trash-purge worker (deletes only), the identity erasure
          and retention-sweeper workers, and any
          ``extra_writer_role_arn_patterns`` such as the MediaConvert output
          role). These write under the correct tenant path by construction and
          cannot carry a session tag. The entities API role copies registry and
          enrollment crops to ``tenants/{t}/face-clusters/`` and
          ``tenants/{t}/faces/{person}/registry-*``; its IAM policy grants only
          those keys, so the exemption adds no other write.

        Object **reads** are deliberately *not* denied here: the only read path
        is the CloudFront OAC service principal (no ``TenantId`` tag) + a valid
        tenant-scoped signature, enforced at the edge.
        """
        bucket_arn = self._bucket.bucket_arn
        stack = Stack.of(self)
        tenant_object_arn = f"{bucket_arn}/{self.TENANT_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        face_crop_object_arn = (
            f"{bucket_arn}/{self.FACE_CROP_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        )

        auto_delete_role_arn = (
            f"arn:aws:iam::{stack.account}:role/{stack.stack_name}-CustomS3AutoDeleteObjects*"
        )
        pipeline_role_arn = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{self._props.resource_prefix}-{self._props.environment}-pipe-role-*"
        )
        entities_api_role_arn = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{self._props.resource_prefix}-{self._props.environment}-entities-api-role"
        )
        # The identity erasure worker and the retention sweeper delete a person's
        # crops under tenants/{t}/faces/{person}/ for every tenant, so they cannot
        # carry a TenantId tag either; their IAM grants only tenants/* (GetObject,
        # DeleteObject). Their roles are LambdaFactory-named in EntityServiceStack
        # (CloudFormation truncates the stack name to 25 characters and the logical
        # id to 25). Without them every purge left the person's registry crops and
        # still reported them deleted.
        entity_stack_role_prefix = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{f'{self._props.resource_prefix}-{self._props.environment}-EntityServiceStack'[:25]}"
        )
        identity_worker_role_arns = [
            f"{entity_stack_role_prefix}-LambdaFactoryIdentityEras-*",
            f"{entity_stack_role_prefix}-LambdaFactoryIdentityRete-*",
        ]
        # The asset service's trash-purge worker deletes a purged asset's derived files
        # for every tenant, so it cannot carry a TenantId tag. Its IAM grant is the real
        # bound (s3:DeleteObject under tenant/*/assets/* only), so the exemption adds no
        # write. Matched by name because AssetServiceStack deploys after this one;
        # CloudFormation truncates the stack name and logical id in the role name.
        trash_purge_role_arn = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{self._props.resource_prefix}-{self._props.environment}-"
            "AssetService*-LambdaFactoryTrashPurgeFn*"
        )
        # The asset service's tenant-erasure worker deletes a deleted tenant's files under
        # tenant/{t}/ for the tenant named by the event, so it cannot carry a TenantId tag
        # either. Its IAM grant is the bound (s3:DeleteObject under tenant/* only). The
        # logical id part of the role name is truncated to 25 characters.
        tenant_erasure_role_arn = (
            f"arn:aws:iam::{stack.account}:role/"
            f"{self._props.resource_prefix}-{self._props.environment}-"
            "AssetService*-LambdaFactoryTenantErasur*"
        )
        exempt_writer_arns = [
            auto_delete_role_arn,
            pipeline_role_arn,
            entities_api_role_arn,
            trash_purge_role_arn,
            tenant_erasure_role_arn,
            *identity_worker_role_arns,
            *self._props.extra_writer_role_arn_patterns,
        ]

        # Statement A — cross-tenant write deny (applies only when a TenantId
        # tag IS present): a tagged writer may only write under its own prefix.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantDerivedWrite",
                effect=iam.Effect.DENY,
                actions=list(self._WRITE_ACTIONS),
                not_resources=[tenant_object_arn, face_crop_object_arn],
                principals=[iam.AnyPrincipal()],
                conditions={"Null": {"aws:PrincipalTag/TenantId": "false"}},
            )
        )

        # Statement B — untagged write deny, exempting system writer roles.
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyUntaggedDerivedWrite",
                effect=iam.Effect.DENY,
                actions=list(self._WRITE_ACTIONS),
                resources=[f"{bucket_arn}/*"],
                principals=[iam.AnyPrincipal()],
                conditions={
                    "Null": {"aws:PrincipalTag/TenantId": "true"},
                    "StringNotLike": {"aws:PrincipalArn": exempt_writer_arns},
                },
            )
        )

    def grant_cloudfront_oac_read(self, distribution_arn: str) -> None:
        """Allow a CloudFront distribution's OAC to read objects (scoped via SourceArn).

        Called from the owning stack with a CloudFront distribution ARN. The value
        may be an exact distribution ARN or an account-scoped pattern
        (``arn:aws:cloudfront::<account>:distribution/*``); the condition uses
        ``ArnLike`` so either form matches. The data plane passes the account-scoped
        pattern because the exact distribution id isn't known when this bucket
        deploys (the distribution is created later by the UI stack) — pinning it
        would require a deploy-time SSM read that fails on a brand-new account and
        can't be ordered without a stack dependency cycle.

        Reads stay gated by the CloudFront OAC service principal and the
        tenant-scoped signed cookie/URL at the edge, not a tagged principal.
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

    # ------------------------------------------------------------------
    # SSM
    # ------------------------------------------------------------------

    def _create_ssm_parameters(self) -> None:
        """Publish the bucket name and ARN to SSM for cross-stack lookup."""
        ssm.StringParameter(
            self,
            "DerivedBucketNameParameter",
            parameter_name=SSMPaths.derived_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake derived-media (proxies/thumbnails) bucket name",
        )
        ssm.StringParameter(
            self,
            "DerivedBucketArnParameter",
            parameter_name=SSMPaths.derived_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake derived-media bucket ARN",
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
        """Reference the Derived bucket by deterministic name (no SSM round-trip)."""
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "derived",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(scope, construct_id, bucket_name)
