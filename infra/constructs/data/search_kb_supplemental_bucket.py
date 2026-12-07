"""Supplemental storage bucket for the per-tenant Bedrock managed Knowledge Bases.

A managed knowledge base with a native multimodal embedding model (TwelveLabs
Marengo) REQUIRES a "multimodal storage destination": an S3 location Bedrock
writes into while it processes media, and from which it later serves the
processed content a ``Retrieve`` hit points at. It must be a DIFFERENT bucket
from the data source, so this is a second bucket rather than a prefix on
``Derived``.

One bucket per deployment, not per tenant. Bedrock partitions its writes as
``aws/bedrock/knowledge_bases/{kb-id}/{data-source-id}/...`` and every tenant
has its own KB, so the prefix layout is tenant-isolated by construction. The KB
service role (SearchServiceStack) is the only writer.

Two lifecycle facts are load-bearing and are why the rules below are shaped the
way they are:

* Bedrock stores TRANSIENT data under ``.../{ds-id}/transient_data`` and deletes
  it itself when processing finishes. The docs recommend a 1-day expiry on that
  path as a safety net for a job that dies mid-way.
* The ``aws/`` prefix as a whole must NOT expire — it also holds the processed
  multimodal content the KB serves. Expiring it deletes the KB's content out from
  under it and fails later ingestion.

S3 lifecycle filters match a key PREFIX, and the transient path has the KB id in
the middle, so the recommended rule cannot be written for KBs that do not exist
yet — and letting the provisioning worker append a rule per KB would be a
read-modify-write on one shared bucket configuration, racing across tenants. So
this bucket carries no expiry rule at all. Instead the deletion path purges
``aws/bedrock/knowledge_bases/{kb-id}/`` when a tenant's provider is removed,
which is the only moment the content under it is known to be unreferenced.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames
from constants import SearchService as SearchSvcConst

from .._cdk import Construct


@dataclass
class SearchKbSupplementalBucketProps:
    """Properties for :class:`SearchKbSupplementalBucket`."""

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class SearchKbSupplementalBucket(Construct):
    """The multimodal storage destination shared by every tenant's knowledge base.

    SSM Parameters:
    - ``/{prefix}/{env}/search/kb-supplemental-bucket-name``
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SearchKbSupplementalBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "Bucket",
            bucket_name=ResourceNames.bucket_name(
                SearchSvcConst.BedrockKnowledgeBase.SUPPLEMENTAL_BUCKET,
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            # SSE-S3: the only reader is the Bedrock service via the KB role, and a
            # customer-managed key would have to be shared with that role and named
            # on the KB. Nothing here is a customer original — it is Bedrock's own
            # working copy of proxies that already live SSE-S3 in Derived.
            encryption=s3.BucketEncryption.S3_MANAGED,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                s3.LifecycleRule(
                    id="IntelligentTiering",
                    enabled=True,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(0),
                        ),
                    ],
                ),
            ],
        )

        ssm.StringParameter(
            self,
            "BucketNameParam",
            parameter_name=SearchSvcConst.BedrockKnowledgeBase.SSMPaths.supplemental_bucket_name(
                props.resource_prefix, props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake Bedrock knowledge-base supplemental storage bucket name",
        )

    @property
    def bucket(self) -> s3.IBucket:
        return self._bucket

    @property
    def bucket_name(self) -> str:
        return self._bucket.bucket_name

    @property
    def bucket_arn(self) -> str:
        return self._bucket.bucket_arn


class SearchKbSourceBucket(Construct):
    """The bucket the worker MIRRORS a tenant's viewing proxies into for its knowledge
    base to read (``kb-source/{tenant}/…``).

    Its own bucket rather than a prefix of the supplemental one: Bedrock refuses a data
    source in the same bucket as its supplemental storage. And a mirror rather than
    Derived itself: the managed S3 connector filters by prefix only, and every file of a
    representation shares one prefix in Derived, so pointing the KB there ingests every
    thumbnail tile (see ``infra/kb_source_mirror.py`` in the search domain).

    SSM Parameters:
    - ``/{prefix}/{env}/search/kb-source-bucket-name``
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SearchKbSupplementalBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)
        self._bucket = s3.Bucket(
            self,
            "Bucket",
            bucket_name=ResourceNames.bucket_name(
                SearchSvcConst.BedrockKnowledgeBase.SOURCE_BUCKET,
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
            ],
        )
        ssm.StringParameter(
            self,
            "BucketNameParam",
            parameter_name=SearchSvcConst.BedrockKnowledgeBase.SSMPaths.source_bucket_name(
                props.resource_prefix, props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake Bedrock knowledge-base proxy mirror (data source) bucket name",
        )

    @property
    def bucket(self) -> s3.IBucket:
        return self._bucket

    @property
    def bucket_name(self) -> str:
        return self._bucket.bucket_name

    @property
    def bucket_arn(self) -> str:
        return self._bucket.bucket_arn
