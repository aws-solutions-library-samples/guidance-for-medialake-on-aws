"""The cold tier's custom-resource provider — one per environment.

 It exists for one reason: to own
the Iceberg table, so that a schema change does not collide with itself the way
``AWS::S3Tables::Table`` replacement does.

WHY ONE SHARED PROVIDER RATHER THAN ONE PER DOMAIN
--------------------------------------------------
The provider's OWN role is what becomes the Lake Formation administrator, and it
is that role — not the CloudFormation deploy role — that calls
``GrantPermissions``. A per-stack provider would mean one account-level
administrator per domain stack, which is more privilege than necessary and
impossible for the data plane to enumerate in advance.

So it lives once here, and domain stacks reach it by service token resolved from
SSM (keeping the repo's SSM-only cross-stack rule). Destroy ordering is already
correct: domain stacks depend on ``DataPlaneStack``, so they are torn down first
and their grants are revoked while this provider still exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, ColdTier

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)

#: Handler source, resolved absolutely — see the ``from_asset`` call below.
_PROVISIONER_SOURCE = Path(__file__).resolve().parent / "cold_tier" / "provisioner"


@dataclass(frozen=True)
class ColdTierProvisionerProps:
    """Properties for :class:`ColdTierProvisioner`."""

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ColdTierProvisioner(Construct):
    """Lambda-backed provider that owns each domain's Iceberg table.

    Publishes ``/{prefix}/{env}/cold-tier/provisioner-service-token`` so each
    domain's ``ColdTierTable`` can create its table against it.
    """

    def __init__(
        self, scope: Construct, construct_id: str, *, props: ColdTierProvisionerProps
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)
        prefix = f"{props.resource_prefix}-{props.environment}"

        self.role = iam.Role(
            self,
            "Role",
            role_name=ColdTier.provisioner_role_name(props.resource_prefix, props.environment),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description=(
                "Cold-tier provisioner. Creates and evolves each domain's Iceberg "
                "table; CloudFormation cannot change one in place."
            ),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        self._grant_permissions(stack, prefix)

        self.function = lambda_.Function(
            self,
            "Fn",
            function_name=f"{prefix}-cold-tier-provisioner",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            # Absolute, derived from this file. A repo-root-relative path resolves
            # inside the jsii Node process, whose working directory is fixed when
            # the kernel starts — so it works from a `cdk` invocation at the repo
            # root and fails from pytest running in infra/.
            code=lambda_.Code.from_asset(str(_PROVISIONER_SOURCE)),
            role=self.role,
            # Schema evolution runs an Athena DDL statement and waits for it, so
            # the timeout has to cover a query, not just an API call.
            timeout=Duration.minutes(5),
            memory_size=256,
            description="Cold-tier Lake Formation grants and Iceberg table lifecycle",
            log_group=logs.LogGroup(
                self,
                "LogGroup",
                retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
                removal_policy=props.removal_policy,
            ),
        )

        self._provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=self.function,
                removal_policy=props.removal_policy,
            ),
        )

        ssm.StringParameter(
            self,
            "ServiceTokenParam",
            parameter_name=ColdTier.SSMPaths.provisioner_service_token(
                props.resource_prefix, props.environment
            ),
            string_value=self._provider.service_token,
            description="Service token for the cold-tier Iceberg table provisioner",
        )

    @property
    def service_token(self) -> str:
        return self._provider.service_token

    def _grant_permissions(self, stack: Stack, prefix: str) -> None:
        """What the provisioner needs, and nothing beyond it."""
        catalog_id = ColdTier.catalog_id(self._props.resource_prefix, self._props.environment)
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="OwnColdTierTables",
                actions=[
                    "s3tables:CreateTable",
                    "s3tables:DeleteTable",
                    "s3tables:GetTable",
                    "s3tables:ListTables",
                    "s3tables:GetNamespace",
                    "s3tables:GetTableBucket",
                    # Creating a table WITH an Iceberg schema writes the initial
                    # metadata file, so it needs the metadata and data writes as
                    # well as CreateTable. Without these the call fails with a
                    # bare `ForbiddenException: Access Denied` while
                    # `iam simulate-principal-policy` reports CreateTable as
                    # allowed — the simulator only sees the action, not the
                    # additional authorizations the API performs internally.
                    "s3tables:GetTableMetadataLocation",
                    "s3tables:UpdateTableMetadataLocation",
                    "s3tables:PutTableData",
                    "s3tables:GetTableData",
                    # Compaction strategy. A new table defaults to `auto`, which
                    # resolves to `binpack` when no sort order is declared —
                    # packing by file size and ignoring the columns queries
                    # actually filter on.
                    "s3tables:PutTableMaintenanceConfiguration",
                    "s3tables:GetTableMaintenanceConfiguration",
                    # Storage class. Both are needed and NEITHER is implied by
                    # CreateTable, which is the trap: passing
                    # ``storageClassConfiguration`` to CreateTable is authorized as
                    # ``PutTableStorageClass``, so the call fails naming a permission
                    # that does not appear anywhere in the code making it. Measured on
                    # a fresh account:
                    #
                    #   not authorized to perform: s3tables:PutTableStorageClass
                    #
                    # from a plain CreateTable. The Get is for the adopt path, where the
                    # provisioner compares the live class against the declared one and
                    # refuses a mismatch — without it, that check fails closed on every
                    # adopt and no table can ever be re-converged.
                    "s3tables:PutTableStorageClass",
                    "s3tables:GetTableStorageClass",
                ],
                resources=[
                    f"arn:aws:s3tables:{stack.region}:{stack.account}:bucket/"
                    f"{ColdTier.table_bucket_name(self._props.resource_prefix, self._props.environment)}",
                    f"arn:aws:s3tables:{stack.region}:{stack.account}:bucket/"
                    f"{ColdTier.table_bucket_name(self._props.resource_prefix, self._props.environment)}/table/*",
                ],
            )
        )
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="EvolveSchemaThroughAthena",
                actions=[
                    "athena:StartQueryExecution",
                    "athena:GetQueryExecution",
                    "athena:GetWorkGroup",
                ],
                # Every domain's cold workgroup, because the provider is shared and
                # runs each domain's ALTER TABLE in that domain's own workgroup.
                resources=[
                    f"arn:aws:athena:{stack.region}:{stack.account}:workgroup/{prefix}-*-cold"
                ],
            )
        )
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="EnsureAccountGlueCatalog",
                actions=[
                    # The federated ``s3tablescatalog`` catalog is an ACCOUNT-level
                    # singleton, so this pair cannot be scoped to this
                    # environment's catalog path the way the statement below is —
                    # the resource being created is the account's catalog itself.
                    # Kept in its own statement so that widening is visible rather
                    # than buried among the per-environment grants.
                    "glue:CreateCatalog",
                    "glue:GetCatalog",
                ],
                resources=[
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog",
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{ColdTier.CATALOG}",
                ],
            )
        )
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="PassS3TablesConnectionToGlue",
                actions=[
                    # CreateCatalog for a FEDERATED catalog names a connection
                    # (``aws:s3tables``) in its input, and Glue treats supplying it as a
                    # pass-through: the caller must hold ``glue:PassConnection`` on that
                    # connection or CreateCatalog fails with AccessDeniedException naming
                    # PassConnection, not CreateCatalog — which is why the CreateCatalog
                    # grant above looked sufficient.
                    #
                    # Measured on a fresh account. It cannot surface where the catalog
                    # already exists, because the provisioner adopts and never calls
                    # CreateCatalog at all — so this was invisible in an environment that
                    # had one, and fatal in the first that did not.
                    "glue:PassConnection",
                ],
                resources=[
                    # The built-in S3 Tables connection, not a wildcard: this role has no
                    # business passing any other connection to Glue.
                    f"arn:aws:glue:{stack.region}:{stack.account}:connection/aws:s3tables",
                ],
            )
        )
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadColdTierCatalog",
                actions=[
                    "glue:GetCatalog",
                    "glue:GetDatabase",
                    "glue:GetDatabases",
                    "glue:GetTable",
                    "glue:GetTables",
                    "glue:UpdateTable",
                ],
                # Scoped to THIS environment's federated catalog path, matching
                # the ARN shape ColdTierTable.grant_writer uses. It was
                # ``database/*`` + ``table/*``, which with glue:UpdateTable in the
                # same statement covered every Glue table in the account — so a
                # defect in this handler could reshape an unrelated table's
                # schema. The namespace and table segments stay wildcarded
                # because the provider is shared by every domain in the
                # environment; the catalog it can reach is not.
                #
                # The bare catalog and the intermediate ``catalog/s3tablescatalog``
                # are load-bearing: the federated path authorizes against a CHAIN
                # of catalog resources, not the table alone (see the comment on
                # ColdTierTable.grant_writer, which was verified by running the
                # MERGE as that role with each variant).
                resources=[
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog",
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{ColdTier.CATALOG}",
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{catalog_id}",
                    f"arn:aws:glue:{stack.region}:{stack.account}:database/{catalog_id}/*",
                    f"arn:aws:glue:{stack.region}:{stack.account}:table/{catalog_id}/*",
                ],
            )
        )
        self.role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteSchemaQueryResults",
                actions=[
                    "s3:GetBucketLocation",
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:ListBucket",
                ],
                # The per-domain results buckets the cold workgroups write to.
                # The pattern anchors on account AND region because the bucket
                # name carries both (S3 names are global — see
                # ColdTierTable._create_results_bucket); the wildcard is the
                # domain segment, since this provider is shared by all of them.
                resources=[
                    f"arn:aws:s3:::{prefix}-*-cold-results-{stack.account}-{stack.region}",
                    f"arn:aws:s3:::{prefix}-*-cold-results-{stack.account}-{stack.region}/*",
                ],
            )
        )

    @staticmethod
    def from_ssm_lookup(scope: Construct, *, resource_prefix: str, environment: str) -> str:
        """Resolve the provider's service token from SSM.

        Used by domain stacks, which must not take a CloudFormation export on the
        data plane.
        """
        return ssm.StringParameter.value_for_string_parameter(
            scope,
            ColdTier.SSMPaths.provisioner_service_token(resource_prefix, environment),
        )
