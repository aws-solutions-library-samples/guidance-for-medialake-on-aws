"""The cross-domain conformed invocation view.

Its own stack, deployed after every domain that publishes an invocation export, for one
reason: a view fails to create if a table it references does not exist yet. Stack
dependencies are the only thing that orders that reliably.

WHY NOT IN A DOMAIN STACK
-------------------------
A cross-domain view must not live inside any one domain's namespace or workgroup. A
namespace is that domain's ownership boundary, so a view over three other domains sitting
inside one of them makes that domain's permissions the de facto gate on everyone's data,
and its Athena spend the place another team's queries show up. So this stack owns its own
Glue database and its own workgroup.

WHY A GLUE DATABASE RATHER THAN AN S3 TABLES NAMESPACE
------------------------------------------------------
S3 Tables namespaces hold Iceberg tables, which have storage. A view is metadata with
none — it is a stored query. It belongs in the ordinary Glue catalog and references the
table-bucket catalog by full qualification.

WHY THE SOURCE NAMES ARE COMPUTED, NOT IMPORTED
-----------------------------------------------
The namespaces and tables are derived from the same ``ColdTier`` helpers the domain
stacks use, rather than passed as CloudFormation exports. An export would couple this
stack to three others such that none of them could change a table without a
cross-stack update, and CloudFormation refuses to delete an exported value that is
still consumed — which is how a stack becomes impossible to roll back. Deterministic
naming gives the same guarantee with no coupling: if the names disagree the view fails
to create, loudly, at the point the mistake was made.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_athena as athena
from aws_cdk import aws_glue as glue

from constants import ColdTier, Reports
from constants._services.cold_tier import conformed_view
from constructs import Construct

CONFORMED_QUERY_NAME = conformed_view.CONFORMED_QUERY_NAME
build_conformed_query_sql = conformed_view.build_conformed_query_sql
executions_source = conformed_view.executions_source
invocations_source = conformed_view.invocations_source


@dataclass
class ConformedViewStackProps:
    environment: str
    resource_prefix: str
    #: Domains publishing a native invocations export, as ``(purpose_domain, tag)``.
    #: Tagged separately because the conformed ``domain`` value is a literal per branch
    #: — see the view builder for why it is not read from the row.
    invocation_domains: tuple[tuple[str, str], ...] = (
        ("models", "models"),
        ("agents", "agents"),
    )
    #: Whether to include the pipelines executions export as playback + nodes. Both come
    #: from the same table, split on ``row_key``.
    include_executions: bool = True
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    tags: dict[str, str] = field(default_factory=dict)


class ConformedViewStack(Stack):
    """Creates the Glue database, workgroup and the conformed view itself."""

    def __init__(
        self, scope: Construct, construct_id: str, *, props: ConformedViewStackProps, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        prefix, env = props.resource_prefix, props.environment
        catalog = ColdTier.catalog_id(prefix, env)
        database_name = f"{prefix}_{env}_conformed".replace("-", "_")
        workgroup_name = f"{prefix}-{env}-conformed-cold"

        # No provisioner token and no bucket ARN lookup: a named query is native
        # CloudFormation, so this stack needs no custom resource and takes no dependency on
        # the cold tier's provisioner. One less thing that has to be deployed and healthy
        # before a saved query can exist.
        database = glue.CfnDatabase(
            self,
            "ConformedDatabase",
            catalog_id=self.account,
            database_input=glue.CfnDatabase.DatabaseInputProperty(
                name=database_name,
                description=(
                    "Cross-domain conformed invocation views. Holds no tables: a view "
                    "is a stored query with no storage."
                ),
            ),
        )
        database.apply_removal_policy(props.removal_policy)

        workgroup = athena.CfnWorkGroup(
            self,
            "ConformedWorkGroup",
            name=workgroup_name,
            description="Runs the cross-domain conformed view DDL and queries",
            recursive_delete_option=True,
            work_group_configuration=athena.CfnWorkGroup.WorkGroupConfigurationProperty(
                # Enforced so a caller cannot redirect results somewhere unencrypted or
                # outside this account's control.
                enforce_work_group_configuration=True,
                publish_cloud_watch_metrics_enabled=True,
                result_configuration=athena.CfnWorkGroup.ResultConfigurationProperty(
                    output_location=(
                        f"s3://{Reports.bucket_name(prefix, env, self.account, self.region)}"
                        f"/{Reports.ATHENA_COLD_CONFORMED_PREFIX}"
                    ),
                    encryption_configuration=(
                        athena.CfnWorkGroup.EncryptionConfigurationProperty(
                            encryption_option="SSE_S3"
                        )
                    ),
                ),
            ),
        )
        workgroup.apply_removal_policy(props.removal_policy)

        sources = [
            invocations_source(
                catalog=catalog,
                database=ColdTier.namespace(prefix, env, domain, "invocations"),
                table=ColdTier.MODELS_INVOCATIONS_TABLE,
                domain=tag,
            )
            for domain, tag in props.invocation_domains
        ]
        if props.include_executions:
            executions_namespace = ColdTier.namespace(prefix, env, "pipelines", "exec")
            sources.extend(
                executions_source(
                    catalog=catalog,
                    database=executions_namespace,
                    table=ColdTier.EXECUTIONS_TABLE,
                    domain=tag,
                    step_rows=step_rows,
                )
                # Parent rows are Playback; step rows are Nodes. One export, two
                # conformed domains, neither needing a writer of its own.
                for tag, step_rows in (("playback", False), ("nodes", True))
            )

        # A NAMED QUERY, not a view. Athena refuses a view whose definition references the
        # federated S3 Tables catalog — measured, and the same wall cost_analytics.py hit
        # for cost facts. See the SQL builder's module docstring for the exact error and
        # for what was proven to work instead.
        query = athena.CfnNamedQuery(
            self,
            "ConformedInvocationsQuery",
            database=database_name,
            name=f"{prefix}-{env}-conformed-invocations",
            description=(
                "Every domain's published invocations, conformed to one shape. "
                "Read-only; materialises nothing."
            ),
            query_string=build_conformed_query_sql(sources),
            work_group=workgroup_name,
        )
        # Explicit, because nothing else creates one. `work_group` is passed the workgroup's
        # NAME — a literal string this stack composed, not a CloudFormation token — so
        # CloudFormation sees no reference between the two resources and is free to create
        # the named query first. That ordering fails the deploy with "WorkGroup is not
        # found", and it fails only SOMETIMES, which is the worst kind of ordering bug to
        # ship. The same note appears on the cost analytics named query.
        query.add_dependency(workgroup)
        query.node.add_dependency(database)

        self.database_name = database_name
        self.workgroup_name = workgroup_name
        self.query_name = f"{prefix}-{env}-conformed-invocations"
