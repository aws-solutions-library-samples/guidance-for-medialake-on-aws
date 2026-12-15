"""Authorization stack with Amazon Verified Permissions (AVP).

This stack creates:
- AVP Policy Store with Cedar schema
- Cognito Identity Source for AVP
- Default Cedar policies (tenant isolation, owner access, self-access, platform
  admin access, tenant-member general access) — permit-only with a single
  structural tenant-isolation forbid
- SSM parameters for cross-stack references (policy store ID, identity source ID)

Note: The custom authorizer Lambda and DynamoDB tables are created in ApiStack
to avoid circular dependencies.
"""

import json
from dataclasses import dataclass

from aws_cdk import Stack
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_verifiedpermissions as avp

from constants import SSMPaths
from constructs._cdk import Construct


@dataclass
class AuthorizationStackProps:
    """Properties for AuthorizationStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        cognito_user_pool_id: Cognito User Pool ID (for SSM lookup or direct reference)
        cognito_user_pool_client_id: Cognito User Pool Client ID
        enable_avp: Enable Amazon Verified Permissions authorization (default: True)
    """

    environment: str
    resource_prefix: str
    cognito_user_pool_id: str | None = None
    cognito_user_pool_client_id: str | None = None
    enable_avp: bool = True


class AuthorizationStack(Stack):
    """CDK Stack for Media Lake authorization infrastructure.

    Creates Amazon Verified Permissions (AVP) policy store, Cedar policies,
    custom authorizer Lambda, and supporting infrastructure.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AuthorizationStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Get Cognito configuration from SSM if not provided
        if not props.cognito_user_pool_id:
            self._user_pool_id = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment),
            )
        else:
            self._user_pool_id = props.cognito_user_pool_id

        if not props.cognito_user_pool_client_id:
            self._user_pool_client_id = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.cognito_user_pool_client_id(props.resource_prefix, props.environment),
            )
        else:
            self._user_pool_client_id = props.cognito_user_pool_client_id

        # Note: DynamoDB tables and authorizer Lambda are now created in ApiStack
        # to avoid circular dependencies. This stack only contains AVP resources.

        # Create AVP Policy Store and Identity Source
        self._policy_store: avp.CfnPolicyStore | None = None
        self._identity_source: avp.CfnIdentitySource | None = None
        if props.enable_avp:
            self._policy_store = self._create_policy_store()
            self._identity_source = self._create_identity_source()
            self._create_default_policies()

        # Create outputs
        self._create_outputs()

    def _create_policy_store(self) -> avp.CfnPolicyStore:
        """Create AVP Policy Store with Cedar schema.

        The schema defines the MediaLake namespace with entity types and actions.
        """
        # Cedar schema for MediaLake
        schema = {
            "MediaLake": {
                "entityTypes": {
                    "User": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "email": {"type": "String", "required": False},
                                # Set by the authorizer when the token carries
                                # platform.*:* (the platform-operators set).
                                "platform_operator": {"type": "Boolean", "required": False},
                                "groups": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::Group"},
                                    "required": False,
                                },
                            },
                        },
                        "memberOfTypes": ["MediaLake::Group"],
                    },
                    "Group": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "permission_sets": {
                                    "type": "Set",
                                    "element": {
                                        "type": "Entity",
                                        "name": "MediaLake::PermissionSet",
                                    },
                                    "required": False,
                                },
                            },
                        }
                    },
                    "PermissionSet": {
                        "shape": {
                            "type": "Record",
                            "attributes": {},
                        }
                    },
                    # UserProfile for /me/* endpoints - user's own profile data
                    "UserProfile": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "user_id": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": True,
                                },
                            },
                        }
                    },
                    "Asset": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "owner": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                                # A resource may instead be
                                # owned by a TEAM (Group). Owner-full-access fires for a
                                # member of the owning team via OwnerTeamFullAccessPolicy.
                                "owner_team": {
                                    "type": "Entity",
                                    "name": "MediaLake::Group",
                                    "required": False,
                                },
                                # Additive sharing: visibility maps.
                                "shared_with_users": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::User"},
                                    "required": False,
                                },
                                "shared_with_teams": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::Group"},
                                    "required": False,
                                },
                                "created_by": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                            },
                        }
                    },
                    "Collection": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "owner": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                                # Team ownership + additive sharing.
                                "owner_team": {
                                    "type": "Entity",
                                    "name": "MediaLake::Group",
                                    "required": False,
                                },
                                "shared_with_users": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::User"},
                                    "required": False,
                                },
                                "shared_with_teams": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::Group"},
                                    "required": False,
                                },
                                # The caller's effective level on this collection
                                # (none, viewer, contributor, editor, admin, owner),
                                # computed by the authorizer from Auth's projection.
                                # The only collection attribute the authorizer sends;
                                # the owner and share attributes above stay declared
                                # for the generic owner and share policies and are no
                                # longer populated for collections.
                                "access_level": {"type": "String", "required": False},
                                # True when the route names no collection instance (list,
                                # create, ``favorites`` and the other literal sub-paths), so
                                # there is no level to compute. Lets the no-access forbid
                                # tell "no instance" from "an instance with no level".
                                "route_scoped": {"type": "Boolean", "required": False},
                            },
                        }
                    },
                    "Pipeline": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "owner": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                                # Tenant-scoped governance
                                # tags, supplied as entity attributes per
                                # evaluation so tag-targeted grants can match
                                # in Cedar (a grant on a tag confers its
                                # actions on every pipeline carrying it).
                                "tags": {
                                    "type": "Set",
                                    "element": {"type": "String"},
                                    "required": False,
                                },
                            },
                        }
                    },
                    "Review": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "owner": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                            },
                        }
                    },
                    # Declared-route authorization entities. Connector / UploadAlias are
                    # upload TARGETS: the 'upload' action is carved out of the broad
                    # tenant-member permit and granted by the target's access mode
                    # (open / restricted to the allow-lists / closed), resolved at
                    # decision time from the Uploads-owned tenant-in-key access rows
                    # (enforced on the VALUE, never carried in the token).
                    "Connector": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                # open | restricted | closed (UploadTargetAccessPolicy).
                                "upload_access": {"type": "String", "required": False},
                                "upload_allowed_users": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::User"},
                                    "required": False,
                                },
                                "upload_allowed_teams": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::Group"},
                                    "required": False,
                                },
                            },
                        }
                    },
                    "UploadAlias": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                # open | restricted | closed (UploadTargetAccessPolicy).
                                "upload_access": {"type": "String", "required": False},
                                "upload_allowed_users": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::User"},
                                    "required": False,
                                },
                                "upload_allowed_teams": {
                                    "type": "Set",
                                    "element": {"type": "Entity", "name": "MediaLake::Group"},
                                    "required": False,
                                },
                            },
                        }
                    },
                    # An upload session (reserved for session-instance Cedar, e.g.
                    # /uploads/{uploadId} reads/aborts under the declared model).
                    "UploadSession": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "owner": {
                                    "type": "Entity",
                                    "name": "MediaLake::User",
                                    "required": False,
                                },
                            },
                        }
                    },
                    # Execution — a pipeline run. Two-lens
                    # authz: visible if the viewer can read its `pipeline` OR any
                    # of its `subject_assets`; the FULL lens (timeline/graph/
                    # replay) requires `pipeline` read.
                    "Execution": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                                "pipeline": {
                                    "type": "Entity",
                                    "name": "MediaLake::Pipeline",
                                    "required": True,
                                },
                                "subject_assets": {
                                    "type": "Set",
                                    "element": {
                                        "type": "Entity",
                                        "name": "MediaLake::Asset",
                                    },
                                    "required": False,
                                },
                            },
                        }
                    },
                    # Entity View Definition — the ``/entity-views`` surface. The
                    # authorizer already maps that route noun to
                    # ``MediaLake::EntityView`` (avp_client._RESOURCE_ENTITY_TYPES);
                    # an undeclared type is tolerated by the store, but the
                    # lifecycle verbs below are NOT: an undeclared ACTION fails
                    # STRICT validation and ``_call_avp`` turns that ClientError
                    # into a fail-closed DENY — so without this block every
                    # publish/archive/rollback would 403 for everyone the day
                    # ENABLE_AVP_AUTHORIZATION is switched on.
                    "EntityView": {
                        "shape": {
                            "type": "Record",
                            "attributes": {
                                "tenant_id": {"type": "String", "required": True},
                            },
                        }
                    },
                },
                "actions": {
                    "create": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            # Connector: the TAMS store preview (media/tams/preview/...)
                            # is decided as ``create`` on ``Connector::"*"`` — whoever may
                            # create a connector may read the store it would watch. The
                            # type alone permits nothing; the policies below decide.
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                                "MediaLake::EntityView",
                                "MediaLake::Connector",
                            ],
                        }
                    },
                    "read": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                                "MediaLake::UserProfile",
                                "MediaLake::Execution",
                                "MediaLake::EntityView",
                            ],
                        }
                    },
                    # Re-drive/abort a run — permission-gated action.
                    "redrive": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": ["MediaLake::Execution"],
                        }
                    },
                    # Upload INTO a target (declared-route authorization). Carved
                    # out of TenantMemberGeneralAccessPolicy and granted only by
                    # UploadTargetAccessPolicy (allow-list attributes) or the
                    # platform-admin permit — so per-connector/alias upload access
                    # is deny-by-default and enforced on the resource value.
                    "upload": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Connector",
                                "MediaLake::UploadAlias",
                            ],
                        }
                    },
                    "update": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                                "MediaLake::UserProfile",
                                "MediaLake::EntityView",
                            ],
                        }
                    },
                    "delete": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                                "MediaLake::EntityView",
                            ],
                        }
                    },
                    "execute": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": ["MediaLake::Pipeline"],
                        }
                    },
                    # --- The 8 governed pipeline actions.
                    # Deny-by-default absolute — grants (per pipeline id or tag)
                    # confer everything including view; every pipeline surface
                    # asks one authorize(action, pipeline) decision point.
                    # ``view`` / ``edit`` / ``deploy`` / ``test`` / ``trigger``
                    # / ``promote`` / ``abort_redrive`` join the existing
                    # ``delete`` (already declared above for Pipeline).
                    **{
                        _pipeline_action: {
                            "appliesTo": {
                                "principalTypes": [
                                    "MediaLake::User",
                                    "MediaLake::Group",
                                ],
                                "resourceTypes": ["MediaLake::Pipeline"],
                            }
                        }
                        for _pipeline_action in (
                            "view",
                            "edit",
                            "deploy",
                            "test",
                            "trigger",
                            "promote",
                            "abort_redrive",
                        )
                    },
                    # Entity-view lifecycle verbs (entity-views:publish in the route
                    # table gates all three). Declared here because STRICT
                    # validation rejects an undeclared action outright, and the
                    # authorizer fails closed on a validation error.
                    **{
                        _lifecycle_action: {
                            "appliesTo": {
                                "principalTypes": [
                                    "MediaLake::User",
                                    "MediaLake::Group",
                                ],
                                "resourceTypes": ["MediaLake::EntityView"],
                            }
                        }
                        for _lifecycle_action in ("publish", "archive", "rollback")
                    },
                    "manage": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                            ],
                        }
                    },
                    "list": {
                        "appliesTo": {
                            "principalTypes": ["MediaLake::User", "MediaLake::Group"],
                            "resourceTypes": [
                                "MediaLake::Asset",
                                "MediaLake::Collection",
                                "MediaLake::Pipeline",
                                "MediaLake::Review",
                                "MediaLake::EntityView",
                            ],
                        }
                    },
                },
            }
        }

        policy_store = avp.CfnPolicyStore(
            self,
            "PolicyStore",
            validation_settings=avp.CfnPolicyStore.ValidationSettingsProperty(
                mode="STRICT",  # Enforce schema validation
            ),
            schema=avp.CfnPolicyStore.SchemaDefinitionProperty(
                cedar_json=json.dumps(schema),
            ),
            description="Media Lake authorization policy store",
        )

        return policy_store

    def _create_identity_source(self) -> avp.CfnIdentitySource:
        """Create Cognito Identity Source for AVP.

        Links Cognito User Pool to AVP for identity federation.
        """
        if not self._policy_store:
            raise ValueError("Policy store must be created before identity source")

        # Get User Pool ARN from ID
        user_pool_arn = (
            f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/{self._user_pool_id}"
        )

        identity_source = avp.CfnIdentitySource(
            self,
            "IdentitySource",
            policy_store_id=self._policy_store.attr_policy_store_id,
            configuration=avp.CfnIdentitySource.IdentitySourceConfigurationProperty(
                cognito_user_pool_configuration=avp.CfnIdentitySource.CognitoUserPoolConfigurationProperty(
                    user_pool_arn=user_pool_arn,
                    client_ids=[self._user_pool_client_id],
                    # Map Cognito entities to Cedar entities
                    group_configuration=avp.CfnIdentitySource.CognitoGroupConfigurationProperty(
                        group_entity_type="MediaLake::Group",
                    ),
                )
            ),
            principal_entity_type="MediaLake::User",
        )

        return identity_source

    def _create_default_policies(self) -> None:
        """Create default Cedar policies for authorization.

        Composition model (RBAC + ABAC, permit-only):
        Cedar evaluates ALL policies against each request. A ``forbid`` that
        matches overrides any ``permit``. With exactly ONE ``forbid`` (tenant
        isolation), the net result is the permit-only / default-deny model:
        if the tenant forbid fires -> DENY; else if ANY permit fires -> ALLOW;
        else -> DENY. No user-authored deny policies exist in v2. The second forbid is the
        Collection no-access forbid (a collection instance the caller has no level on).

        The Cedar/AVP tier implements the *in-tenant grant* (ABAC) stage of the
        composition. The *coarse capability RBAC* stage (does the principal hold
        the required scope?) is enforced UPSTREAM at the edge authorizer via
        ``permission_granted`` — a request only reaches AVP after passing that
        gate. So a PERMIT here means "in-tenant, and the edge already confirmed
        the capability".

        The 5-policy set:
        1. Tenant Isolation (CRITICAL) - deny cross-tenant access. 1b: Collection no-access
           - deny a collection instance on which the caller's level is none or absent.
        2. Owner Full Access - resource owners have full access (fires only when a
           real ``owner`` attribute is supplied; owner-at-decision
           -time resolution — until then the edge omits ``owner`` and this stays
           dormant for non-self resources).
        3. Self-Access - users can access their own UserProfile (/me/*).
        4. Platform Admin Full Access - platform admins have full in-tenant access.
        5. Tenant-Member General Access - any in-tenant principal may
           act on a same-tenant resource at the Cedar level; the coarse capability
           filtering already happened at the edge. This is the interim in-tenant
           grant branch. The more granular ABAC checks (team-mapped, connector
           -origin, explicit Resource Grant) are later stories (2.7).
        """
        if not self._policy_store:
            raise ValueError("Policy store must be created before policies")

        # Policy 1: Tenant Isolation (CRITICAL)
        avp.CfnPolicy(
            self,
            "TenantIsolationPolicyV2",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
forbid(principal, action, resource)
when {
  principal has tenant_id &&
  resource has tenant_id &&
  principal.tenant_id != resource.tenant_id
};
""".strip(),
                    description="Critical: Deny all cross-tenant access",
                )
            ),
        )

        # Policy 1b: Collection no-access (the SECOND forbid, deliberately narrow).
        # The authorizer computes the caller's level on a collection instance from Auth's
        # projection. A level of ``none``, or no level at all on an instance route, denies
        # every action: record-level access must not depend on each service remembering to
        # check. A route that names no instance (list, create, literal sub-paths) is marked
        # ``route_scoped`` by the authorizer and is left to its coarse capability. The forbid
        # only ever narrows, and only for the Collection type.
        avp.CfnPolicy(
            self,
            "CollectionNoAccessForbidPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
forbid(principal, action, resource is MediaLake::Collection)
when {
  !(resource has route_scoped && resource.route_scoped) &&
  !(resource has access_level && resource.access_level != "none")
};
""".strip(),
                    description="Deny any action on a collection the caller has no level on",
                )
            ),
        )

        # Policy 2: Owner Full Access
        avp.CfnPolicy(
            self,
            "OwnerFullAccessPolicyV2",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  resource has owner &&
  resource.owner == principal
};
""".strip(),
                    description="Resource owners have full access",
                )
            ),
        )

        # Policy 2b: Owner-Team Full Access
        # A resource owned by a TEAM grants full access to that team's members.
        # ``resource.owner_team`` is a Group entity; ``principal in
        # resource.owner_team`` is true for a member (the principal's Group parents
        # include their teams — see avp_client). Non-members fall through (deny
        # unless another permit fires).
        avp.CfnPolicy(
            self,
            "OwnerTeamFullAccessPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  resource has owner_team &&
  principal in resource.owner_team
};
""".strip(),
                    description="Members of an owning team have full access (team-owned resources)",
                )
            ),
        )

        # Policy 2c: Additive Share Access
        # A resource shared with the principal (directly, or with a team the
        # principal belongs to) grants access WITHOUT changing ownership. Sharing
        # is additive: this is a pure permit that composes with the owner/tenant
        # branches; it never rewrites ownership and never crosses tenants (the
        # tenant-isolation forbid still overrides).
        avp.CfnPolicy(
            self,
            "SharedResourceAccessPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  (resource has shared_with_users && principal in resource.shared_with_users) ||
  (resource has shared_with_teams && principal in resource.shared_with_teams)
};
""".strip(),
                    description="Resources shared with a user or their team grant additive access",
                )
            ),
        )

        # Policy 3: Self-Access (for UserProfile resources)
        avp.CfnPolicy(
            self,
            "SelfAccessPolicyV2",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  resource has user_id &&
  resource.user_id == principal
};
""".strip(),
                    description="Users can access their own profile (UserProfile resources)",
                )
            ),
        )

        # Policy 4: Platform Operator Full Access
        # Keys on the principal's platform_operator attribute, which the
        # authorizer sets only from the platform.*:* scope (the platform-operators
        # set, a direct grant). It used to trust membership of a Cognito group
        # named "PlatformAdministrators"; groups are pool-wide names, not
        # authority. New logical ID: AVP cannot change a policy's principal scope.
        avp.CfnPolicy(
            self,
            "PlatformOperatorFullAccessPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  principal has platform_operator &&
  principal.platform_operator &&
  principal has tenant_id &&
  resource has tenant_id &&
  principal.tenant_id == resource.tenant_id
}
unless {
  action == MediaLake::Action::"upload"
};
""".strip(),
                    # Upload is carved out so a CLOSED target is closed to
                    # operators too; they upload through UploadTargetAccessPolicy
                    # like everyone else.
                    description="Platform operators have full access within tenant (upload excepted)",
                )
            ),
        )

        # Policy 5: Tenant-Member General Access
        # Permits any in-tenant principal to act on a same-tenant resource at the
        # Cedar level. This is the interim "in-tenant grant" (ABAC stage 3) branch:
        # the coarse capability RBAC (which actions the principal may perform) has
        # already been enforced at the edge (`permission_granted`) before AVP is
        # called, so Cedar's remaining job here is to ensure only IN-TENANT access
        # passes — complementing the tenant-isolation forbid. It is deliberately
        # broad; finer ABAC (ownership via real attributes, team-mapping,
        # connector-origin, explicit Resource Grants) lands later.
        # Logical ID has no V2 suffix — this is the first version of this policy.
        avp.CfnPolicy(
            self,
            "TenantMemberGeneralAccessPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action, resource)
when {
  principal has tenant_id &&
  resource has tenant_id &&
  principal.tenant_id == resource.tenant_id
}
unless {
  action == MediaLake::Action::"upload"
};
""".strip(),
                    # NOTE: AWS::VerifiedPermissions::Policy caps Description at
                    # 150 chars — CloudFormation early-validation rejects longer
                    # (found live: it aborted a 41-stack deploy). Locked by test.
                    description="In-tenant members may act on same-tenant resources; "
                    "the 'upload' action is carved out (UploadTargetAccessPolicy)",
                )
            ),
        )

        # Policy 6: Upload Target Access (declared-route authorization).
        # The 'upload' action is carved out of the broad in-tenant and
        # platform-operator permits above and granted only here, by the target's
        # access mode, resolved at decision time from the Uploads-owned
        # tenant-in-key access row:
        #   * open (the default: no row, or no mode set): anyone in the tenant.
        #     The uploads:create capability is checked at the edge before Cedar,
        #     so "anyone" means anyone whose role, teams or grants carry it.
        #   * restricted: only principals in the allow-lists.
        #   * closed: nobody, platform operators included.
        # Permit-only: closed is "no permit fires", preserving the single-forbid
        # composition invariant. The tenant-isolation forbid still overrides.
        avp.CfnPolicy(
            self,
            "UploadTargetAccessPolicy",
            policy_store_id=self._policy_store.attr_policy_store_id,
            definition=avp.CfnPolicy.PolicyDefinitionProperty(
                static=avp.CfnPolicy.StaticPolicyDefinitionProperty(
                    statement="""
permit(principal, action == MediaLake::Action::"upload", resource)
when {
  principal has tenant_id &&
  resource has tenant_id &&
  principal.tenant_id == resource.tenant_id &&
  resource has upload_access &&
  (resource.upload_access == "open" ||
   (resource.upload_access == "restricted" &&
    ((resource has upload_allowed_users && principal in resource.upload_allowed_users) ||
     (resource has upload_allowed_teams && principal in resource.upload_allowed_teams))))
};
""".strip(),
                    description="Upload into a connector/alias target by its access mode: "
                    "open, restricted to its allow-lists, or closed",
                )
            ),
        )

    def _create_outputs(self) -> None:
        """Publish AVP identifiers to SSM Parameter Store.

        Cross-stack references use SSM (not CloudFormation exports) so that
        per-prefix deployments (e.g. ``ml2`` and ``ml23``) never collide on a
        shared, static export name, and so paths follow the standard
        ``/{resource_prefix}/{environment}/...`` convention.
        """
        # AVP Policy Store ID (if enabled)
        if self._props.enable_avp and self._policy_store:
            ssm.StringParameter(
                self,
                "PolicyStoreIdParam",
                parameter_name=SSMPaths.avp_policy_store_id(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value=self._policy_store.attr_policy_store_id,
                description="AVP Policy Store ID",
            )

            # Identity Source ID
            if self._identity_source:
                ssm.StringParameter(
                    self,
                    "IdentitySourceIdParam",
                    parameter_name=SSMPaths.avp_identity_source_id(
                        self._props.resource_prefix, self._props.environment
                    ),
                    string_value=self._identity_source.attr_identity_source_id,
                    description="AVP Identity Source ID",
                )

    @property
    def policy_store(self) -> avp.CfnPolicyStore | None:
        """Get the AVP Policy Store (None if AVP disabled)."""
        return self._policy_store

    @property
    def identity_source(self) -> avp.CfnIdentitySource | None:
        """Get the AVP Identity Source (None if AVP disabled)."""
        return self._identity_source
