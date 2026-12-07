"""S3 Vector Store construct for vector embedding storage.

Creates the S3 Vector Bucket and the S3-Vectors-backed indexes the vector plane
declares. Both are provisioned at deploy time via CDK. Per-tenant indexes are
created at runtime by the vector plane's provisioning path using the boto3
``s3vectors`` SDK.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_s3vectors as s3vectors
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths
from constants import Vectors as VectorsConst

from .._cdk import Construct


@dataclass
class S3VectorStoreProps:
    """Properties for S3VectorStore construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix from config (e.g., "mlake")
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Indexes that are NOT vector-plane declarations (``{construct_id, index_name,
    #: dimension, distance_metric, data_type}``), e.g. the voice registry's
    #: route-less cluster index. Created with the same call and bucket dependency.
    extra_indices: tuple[dict, ...] = ()


class S3VectorStore(Construct):
    """S3 Vector Bucket and the S3-Vectors-backed indexes of the vector plane.

    Creates:
    - One CfnVectorBucket for embedding storage
    - One CfnIndex per ``Vectors.S3_VECTOR_INDICES`` entry — that is, per
      declaration in ``backend/src/indexes/infra/vector_mappings.py`` whose
      ``backend`` is ``s3_vector``
    - SSM parameters for bucket name and ARN

    The indexes are DERIVED from the canonical declarations rather than written
    out here. Hand-maintained ``CfnIndex`` blocks are what let the previous plane
    accumulate four indexes whose names, dimensions and metrics had to be kept in
    agreement with the registry by hand — and a mismatch there is not a deploy
    failure, it is a runtime rejection of every vector of the wrong width.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: S3VectorStoreProps,
    ) -> None:
        super().__init__(scope, construct_id)

        bucket_name = ResourceNames.vector_bucket_name(
            props.environment,
            props.resource_prefix,
        )
        # Store the name string — CfnVectorBucket.ref returns the ARN, not the
        # name, so we must pass the name explicitly to CfnIndex and SSM params.
        self._bucket_name = bucket_name

        # 1. Create S3 Vector Bucket
        self._bucket = s3vectors.CfnVectorBucket(
            self,
            "VectorBucket",
            vector_bucket_name=bucket_name,
        )
        self._bucket.apply_removal_policy(props.removal_policy)

        # 2. One index per s3_vector-backed declaration.
        #
        # Seeded at deploy rather than on first use because the alternative is a
        # pipeline that imports and deploys cleanly and then fails at its store
        # step on first run — a correct error, discovered at the worst moment. The
        # registry record that makes an index *resolvable* is written separately by
        # the bootstrap seeder, so seeding the physical index here cannot change
        # which index an existing embedding path resolves to.
        #
        # `construct_id` comes from the declaration's ordinal, which is never
        # reused, so a logical id here is stable for the life of the index and a
        # new declaration cannot silently replace an existing resource.
        self._indices: dict[str, s3vectors.CfnIndex] = {}
        for spec in (*VectorsConst.S3_VECTOR_INDICES, *props.extra_indices):
            index = s3vectors.CfnIndex(
                self,
                spec["construct_id"],
                vector_bucket_name=bucket_name,
                index_name=spec["index_name"],
                dimension=spec["dimension"],
                distance_metric=spec["distance_metric"],
                data_type=spec["data_type"],
            )
            index.add_dependency(self._bucket)
            self._indices[spec["index_name"]] = index

        # 3. Publish SSM parameters for cross-stack references
        self._create_ssm_parameters(props.resource_prefix, props.environment)

    def _create_ssm_parameters(self, resource_prefix: str, environment: str) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.s3_vector_bucket_name(resource_prefix, environment),
            string_value=self._bucket_name,
            description="S3 Vector Bucket name",
        )

        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.s3_vector_bucket_arn(resource_prefix, environment),
            string_value=self._bucket.attr_vector_bucket_arn,
            description="S3 Vector Bucket ARN",
        )

    @property
    def bucket_name(self) -> str:
        """Returns the S3 Vector Bucket name."""
        return self._bucket_name

    @property
    def bucket_arn(self) -> str:
        """Returns the S3 Vector Bucket ARN."""
        return self._bucket.attr_vector_bucket_arn
