"""The environment's S3 Tables bucket — the substrate under the cold tier.

WHY THIS IS IN THE DATA PLANE AND NOT IN A DOMAIN
-------------------------------------------------
A table bucket is a stateful, account-quota-limited container, and infra rule 7
puts stateful resources in ``DataPlaneStack``. Each domain still owns its own
namespace and table inside it (see ``ColdTierTable``), scoped by IAM so a
domain's writer cannot touch another domain's namespace. This is the same shape
the platform already uses for OpenSearch: one shared cluster, per-domain logical
isolation.

WHY THE REMOVAL POLICY MATTERS MORE HERE THAN ELSEWHERE
-------------------------------------------------------
For cost facts this bucket is the ONLY place the full history exists. The hot
DynamoDB copy is TTL-deleted and the warm OpenSearch copy is a bounded,
ISM-expired projection. So a DESTROY here is not "lose a rebuildable cache", it
is "lose the money record". It follows the stack policy today because no
production environment is referenced yet, and it is called out explicitly rather
than left implicit: production retention must be set before the first production
deployment.

UNREFERENCED FILE REMOVAL
-------------------------
Enabled deliberately. Iceberg MERGE rewrites data files, and this tier is written
by an at-least-once stream consumer, so orphaned files accumulate steadily.
Unreferenced-file removal only deletes files no live snapshot points at, so it
cannot remove a readable row — but it will remove the ability to time-travel to a
snapshot older than the window, which is why the window is generous rather than
minimal.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import CfnOutput, CustomResource, RemovalPolicy, Stack
from aws_cdk import aws_s3tables as s3tables
from aws_cdk import aws_ssm as ssm

from constants import ColdTier

from .._cdk import Construct
from .cold_tier_provisioner import ColdTierProvisioner, ColdTierProvisionerProps


@dataclass(frozen=True)
class ColdTierBucketProps:
    """Properties for :class:`ColdTierBucket`."""

    environment: str
    resource_prefix: str
    #: Days a file may remain unreferenced by any snapshot before deletion.
    #: Generous on purpose: it bounds how far back a snapshot can be read, and
    #: reclaiming storage is worth far less than being able to audit a disputed
    #: cost figure from last month.
    unreferenced_days: int = 30
    #: Days a non-current file is kept after being superseded.
    noncurrent_days: int = 30
    #: Follows the stack policy. See the module docstring: for cost facts this
    #: bucket is the only full copy, so production must set RETAIN.
    #:
    #: RETAIN is the DEFAULT, deliberately. This bucket holds the only full copy of
    #: every domain's cost facts — the hot DynamoDB rows expire by TTL once they
    #: are archived here, so a DESTROY that ran by omission takes the chargeback
    #: audit trail with it and nothing else has it. A caller that genuinely wants
    #: the bucket torn down (a dev environment, the cleanup pipeline) says so
    #: explicitly, which is the direction the danger should point: forgetting now
    #: keeps data instead of deleting it.
    removal_policy: RemovalPolicy = RemovalPolicy.RETAIN
    #: Ensure the account-level ``s3tablescatalog`` federated Glue catalog exists.
    #:
    #: ON by default, which it could not be while this was an
    #: ``AWS::Glue::Catalog`` L1: the catalog is an account SINGLETON and the L1
    #: fails the whole stack when it already exists, so defaulting it on made the
    #: second environment in any account undeployable. It is now an IDEMPOTENT
    #: custom resource — first environment creates, the rest adopt — so the
    #: failure mode that forced the old default is gone.
    #:
    #: Leaving it off is a real cost, verified in ``<dev-account>``: with no
    #: catalog, ``glue get-catalogs`` is empty, every Athena query against the
    #: cold tier fails ``CATALOG_NOT_FOUND``, and ``ColdTierTable``'s schema
    #: reconcile cannot run either because it evolves schema through Athena DDL.
    #: Set it false only where the integration is managed out of band.
    register_glue_catalog: bool = True


class ColdTierBucket(Construct):
    """S3 Tables bucket holding every domain's cold namespace.

    SSM Parameters published:

    * ``/{resource_prefix}/{environment}/cold-tier/table-bucket-arn``
    * ``/{resource_prefix}/{environment}/cold-tier/table-bucket-name``
    """

    def __init__(self, scope: Construct, construct_id: str, *, props: ColdTierBucketProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self.bucket_name = ColdTier.table_bucket_name(props.resource_prefix, props.environment)

        self.table_bucket = s3tables.CfnTableBucket(
            self,
            "TableBucket",
            table_bucket_name=self.bucket_name,
            encryption_configuration=s3tables.CfnTableBucket.EncryptionConfigurationProperty(
                # S3-managed rather than the platform CMK: Athena and the S3
                # Tables maintenance jobs both read these files, and a CMK here
                # means every one of those principals needs a grant on the key.
                # The data is cost metadata, not content, and the bucket is not
                # publicly reachable.
                sse_algorithm="AES256",
            ),
            unreferenced_file_removal=(
                s3tables.CfnTableBucket.UnreferencedFileRemovalProperty(
                    status="Enabled",
                    unreferenced_days=props.unreferenced_days,
                    noncurrent_days=props.noncurrent_days,
                )
            ),
        )
        self.table_bucket.apply_removal_policy(props.removal_policy)

        ssm.StringParameter(
            self,
            "TableBucketArnParam",
            parameter_name=ColdTier.SSMPaths.table_bucket_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self.table_bucket.attr_table_bucket_arn,
            description="S3 Tables bucket holding every domain's cold-tier namespace",
        )
        ssm.StringParameter(
            self,
            "TableBucketNameParam",
            parameter_name=ColdTier.SSMPaths.table_bucket_name(
                props.resource_prefix, props.environment
            ),
            string_value=self.bucket_name,
            description="Name of the cold-tier S3 Tables bucket",
        )

        CfnOutput(
            self,
            "ColdTierTableBucketArn",
            value=self.table_bucket.attr_table_bucket_arn,
            description="Cold-tier S3 Tables bucket ARN",
        )

        # The provisioner is per-ENVIRONMENT infrastructure and is always created.
        # It owns the Iceberg table in every environment, so gating it behind the
        # account-singleton catalog flag would leave the domain stacks reading a
        # service token nobody publishes — a clean-account deploy then fails while
        # building the changeset, with "Unable to fetch parameters" and no failed
        # resource to point at. The repo's SSM deploy-order guardrail caught that.
        self.provisioner = ColdTierProvisioner(
            self,
            "Provisioner",
            props=ColdTierProvisionerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # Created AFTER the provisioner, because it is served BY the provisioner.
        # The dependency therefore runs the other way from the old L1 version,
        # where the provisioner depended on the catalog purely for ordering.
        #
        # Losing that ordering is safe: a table's first Create talks only to the
        # S3 Tables API and returns before any Glue or Athena call, so a brand-new
        # table does not need the catalog. Only the schema reconcile on a later
        # Update does, and by then this resource has converged.
        self.glue_catalog: CustomResource | None = None
        if props.register_glue_catalog:
            self.glue_catalog = self._register_glue_catalog()

    def _register_glue_catalog(self) -> CustomResource:
        """Ensure S3 Tables is federated into the Glue catalog, idempotently.

        Without this, every Athena query against the cold tier fails — the tables
        exist, but nothing has told the Glue catalog they do. Verified in
        ``<dev-account>``, where ``glue get-catalogs`` returned an empty list and
        Athena answered ``CATALOG_NOT_FOUND`` for a table bucket that was plainly
        there. The provisioner's schema reconcile is affected the same way,
        because it evolves schema through Athena DDL.

        WHY A CUSTOM RESOURCE RATHER THAN ``AWS::Glue::Catalog``
        -------------------------------------------------------
        The catalog is an account-level singleton and the L1 fails the stack when
        it already exists, so the flag had to default OFF and every account needed
        exactly one nominated environment. The handler converges instead: it reads
        the catalog, adopts it if present, creates it if not, and treats a lost
        race as success. That is what lets the flag default ON.

        WHY THE DEFAULT PERMISSIONS DEFER TO IAM
        ----------------------------------------
        A federated catalog is Lake Formation-governed, and LF is AND-ed with
        IAM: a principal needs BOTH. So the defaults grant ``ALL`` to
        ``IAM_ALLOWED_PRINCIPALS``, telling Lake Formation to stand aside and let
        IAM decide.

        The first version left both lists EMPTY, reasoning that an IAM-allow-all
        default would undo the per-namespace scoping each domain's writer role is
        built around. That was wrong in a way only a real query revealed: empty
        defaults do not scope access, they grant nothing at all, so Athena
        reported "Table executions not found in database ..." for a table that
        plainly existed.

        Deferring to IAM is also the model the rest of this platform uses, and the
        scoping is real rather than nominal: each domain's writer is confined to
        its own namespace by an ``s3tables:namespace`` condition and to its own
        Glue database ARN. A second, LF-shaped copy of that boundary would mean
        maintaining the same rule twice — and would need the deploying role to be
        a Lake Formation administrator, an account-level prerequisite this stack
        cannot assert.
        """
        stack = Stack.of(self)
        return CustomResource(
            self,
            # NOT "S3TablesCatalog": that logical id held an AWS::Glue::Catalog,
            # and CloudFormation refuses to change a resource's type in place
            # ("Update of resource type is not permitted"). A new id makes this a
            # create-plus-delete — and the delete is harmless because the
            # handler's Delete deliberately leaves the account-level catalog
            # alone.
            "S3TablesCatalogResource",
            service_token=self.provisioner.service_token,
            resource_type="Custom::ColdTierGlueCatalog",
            # The catalog outlives any one environment. RETAIN keeps the intent
            # explicit even though the handler's Delete is already a no-op.
            removal_policy=RemovalPolicy.RETAIN,
            properties={
                "Action": "GlueCatalog",
                "CatalogName": ColdTier.CATALOG,
                "FederatedIdentifier": (
                    f"arn:aws:s3tables:{stack.region}:{stack.account}:bucket/*"
                ),
            },
        )

    @property
    def table_bucket_arn(self) -> str:
        return self.table_bucket.attr_table_bucket_arn
