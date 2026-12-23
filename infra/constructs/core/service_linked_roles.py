"""Account-level service-linked roles Media Lake needs before anything deploys.

A service-linked role (SLR) is created once per ACCOUNT, not per deployment, and
several AWS services refuse to work until theirs exists. The one that bites is
OpenSearch: placing a domain in a VPC fails outright with

    Before you can proceed, you must enable a service-linked role to give
    Amazon OpenSearch Service permissions to access your VPC.

A brand-new account has no SLRs at all, so a first ``cdk deploy`` into one
rolls DataPlaneStack back on that error. Found live deploying to a fresh
account (test deployment / <account-id>).

**This mirrors the CICD route, which already solved it.** ``cicd/medialake.yaml``
creates the same roles from a ``Custom::ServiceLinkedRoleManager`` before any
other resource. That template only runs for pipeline-managed deployments, so a
direct ``cdk deploy`` into a fresh account never benefited from it. Both paths
now do the same thing, and this file is the CDK half.

**Why idempotency is the whole design problem.** These roles usually already
exist — any prior deploy, or a colleague clicking through the console once,
creates them — and CloudFormation's native ``AWS::IAM::ServiceLinkedRole``
FAILS when the role is present. That would make this construct break every
account it was supposed to help. So the SDK call is issued directly and the
"already taken" error is ignored.

**Ignoring exactly one error code, verified against the API rather than
assumed.** Measured against a live account:

* role already exists → ``InvalidInput`` — *"Service role name
  AWSServiceRoleForAmazonOpenSearchService has been taken in this account"*
* service name not valid → ``AccessDenied`` — *"... is not a valid AWS service
  name (Service Principal)"*

The two are DIFFERENT codes, which is what makes ``InvalidInput`` safe to
swallow: a typo in the service list still fails the deploy loudly instead of
being silently skipped forever. Had both returned the same code, this would
have needed a real custom-resource Lambda (as the CICD template uses) to tell
them apart.

**Nothing is deleted on stack removal.** There is deliberately no ``on_delete``:
an SLR is account-scoped shared state that other deployments — and other
services entirely — depend on. Tearing one down with a stack would break every
remaining OpenSearch domain in the account. They cost nothing to leave behind.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import aws_iam as iam
from aws_cdk import custom_resources as cr

from constructs._cdk import Construct

#: Service principals whose SLRs Media Lake requires, and why each is here.
#:
#: This list and ``cicd/medialake.yaml``'s match exactly (pinned by
#: ``test_matches_the_cicd_template_list``), so the two provisioning routes
#: cannot drift:
#:
#: * ``opensearchservice`` — the search/index tier's VPC domains. This is the
#:   one whose absence fails a deploy.
#: * ``es`` — the legacy Elasticsearch principal. Same service, older name;
#:   kept because the CICD template creates it and some API paths still
#:   reference it.
#: * ``osis`` — OpenSearch Ingestion.
#: * ``rds`` — Neptune Database, which runs on RDS infrastructure and needs
#:   ``AWSServiceRoleForRDS``. Missing since Neptune Analytics was replaced; on an
#:   account that never used RDS the DBCluster failed creating with "Verify that
#:   you have permission to create service linked role" (test deployment, Oct 31 2026).
#:   Also in the CICD template's list.
#: * ``ecs`` — the ecs_fargate pipeline-node tier's cluster and tasks. ECS
#:   normally creates this on first use, so it is here for the same reason as
#:   the rest: a fresh account should not discover the gap mid-deploy.
#: * ``batch`` — the aws_batch GPU node tier. Its compute environment is MANAGED
#:   with no ``ServiceRole``, so Batch creates ``AWSServiceRoleForBatch`` itself
#:   inside CreateComputeEnvironment, the same in-deploy creation that failed for
#:   RDS on a dev environment.
DEFAULT_SERVICE_PRINCIPALS: tuple[str, ...] = (
    "opensearchservice.amazonaws.com",
    "es.amazonaws.com",
    "osis.amazonaws.com",
    "rds.amazonaws.com",
    "ecs.amazonaws.com",
    "batch.amazonaws.com",
)

#: Added to the list above when ``network.private_deployment`` is on:
#:
#: * ``elasticloadbalancing``: that mode, and only that mode, creates a load balancer;
#: * ``network.bedrock-agentcore``: the agent runtimes then run in the VPC
#:   (``AWSServiceRoleForBedrockAgentCoreNetwork``, the runtimes' network interfaces);
#: * ``bedrock-agentcore``: the gateway's targets reach the private API through VPC
#:   Lattice (``AWSServiceRoleForBedrockAgentCoreGatewayNetwork``).
#:
#: None of the three existed in the dev account before this mode.
PRIVATE_DEPLOYMENT_SERVICE_PRINCIPALS: tuple[str, ...] = (
    "elasticloadbalancing.amazonaws.com",
    "network.bedrock-agentcore.amazonaws.com",
    "bedrock-agentcore.amazonaws.com",
)

#: The error code AWS returns when the role is already present. See the module
#: docstring — this is measured, not assumed, and is deliberately narrower than
#: "any failure".
_ALREADY_EXISTS_ERROR_CODE = "InvalidInput"


@dataclass
class ServiceLinkedRolesProps:
    """Properties for :class:`ServiceLinkedRoles`."""

    #: Override the service list (tests, or an environment that needs more).
    service_principals: tuple[str, ...] = field(default=DEFAULT_SERVICE_PRINCIPALS)


class ServiceLinkedRoles(Construct):
    """Creates each required service-linked role, skipping any that exist.

    Instantiate EARLY — in the stack at the root of the dependency graph — so
    every downstream stack that needs one of these services finds its role
    already present.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: ServiceLinkedRolesProps | None = None,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props or ServiceLinkedRolesProps()

        for service_principal in self._props.service_principals:
            # e.g. "opensearchservice.amazonaws.com" -> "Opensearchservice".
            # Only a construct id, not the role name — AWS derives the real
            # role name (AWSServiceRoleForAmazonOpenSearchService) itself, and
            # that name is deliberately NOT hardcoded here: the mapping from
            # principal to role name is inconsistent across services, and
            # getting it wrong is how the CICD template's own existence check
            # came to always miss (it computes
            # "AWSServiceRoleForOPENSEARCHSERVICE", which never matches, and
            # only its error-string fallback saves it).
            slug = service_principal.split(".", 1)[0].capitalize()

            call = cr.AwsSdkCall(
                service="IAM",
                action="createServiceLinkedRole",
                parameters={"AWSServiceName": service_principal},
                physical_resource_id=cr.PhysicalResourceId.of(f"slr-{service_principal}"),
                # The skip-if-exists behaviour. Narrow by design: an invalid
                # service name surfaces as AccessDenied and still fails.
                ignore_error_codes_matching=_ALREADY_EXISTS_ERROR_CODE,
            )

            cr.AwsCustomResource(
                self,
                f"Slr{slug}",
                on_create=call,
                # Re-asserted on update so an account whose role was deleted
                # out of band heals on the next deploy instead of failing the
                # next OpenSearch change. Harmless when it already exists.
                on_update=call,
                # No on_delete — see the module docstring.
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["iam:CreateServiceLinkedRole"],
                            # CreateServiceLinkedRole authorizes on the role it
                            # would create, whose path is service-owned and not
                            # known here; AWS documents no narrower scoping for
                            # this action.
                            resources=["*"],
                        )
                    ]
                ),
            )
