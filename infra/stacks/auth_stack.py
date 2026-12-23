"""Authentication stack with Cognito User Pool, Identity Pool, and OAuth configuration."""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CfnOutput, CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_wafv2 as wafv2

from constants import CloudWatch, Edge, ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.core.managed_login_branding import add_managed_login_branding
from constructs.edge import waf_rules

# Maps the per-environment MFA config string to the CDK enum. "optional" keeps
# TOTP available without forcing it on users (the default).
_MFA_MODES: dict[str, cognito.Mfa] = {
    "off": cognito.Mfa.OFF,
    "optional": cognito.Mfa.OPTIONAL,
    "required": cognito.Mfa.REQUIRED,
}


#: Custom attributes the platform owns. Authorization and tenant scope used to
#: be read from them, and they must never be writable by end users, through the
#: SPA's own token (UpdateUserAttributes) or through an IdP attribute mapping.
PROTECTED_CUSTOM_ATTRIBUTES: frozenset[str] = frozenset(
    {"tenant_id", "role", "permissions", "teams"}
)

#: Custom attributes that federation populates from IdP assertions. Cognito
#: writes mapped attributes with the app client's permissions on every
#: federated sign-in, so these must stay writable.
FEDERATION_CUSTOM_ATTRIBUTES: tuple[str, ...] = ("idp_source", "idp_groups")


@dataclass
class InitialUserConfig:
    """Configuration for the initial Cognito user to create during deployment.

    This user will be created via AdminCreateUser API with email as the username.
    The user will need to set their password on first login.

    Attributes:
        first_name: User's first name (maps to given_name attribute)
        last_name: User's last name (maps to family_name attribute)
        email: User's email address (used as username and email attribute)
    """

    first_name: str
    last_name: str
    email: str


@dataclass
class FederatedIdPProps:
    """A single enterprise identity provider registered on the user pool.

    Plain CDK-side mirror of ``config.models.yaml_models.FederatedIdPConfig`` (kept
    a dataclass so the stack layer carries no Pydantic dependency, exactly like
    ``InitialUserConfig`` mirrors the initial-user YAML model).

    Naming is snake_case (repo convention). ``group_mapping`` is external group →
    Media Lake team; ``tenant_id`` is the explicit provisioning contract a JIT user
    of this IdP joins (tenant-membership reconciliation).
    """

    idp_id: str
    type: str  # "SAML" | "OIDC"
    tenant_id: str
    metadata_url: str | None = None
    issuer: str | None = None
    client_id: str | None = None
    client_secret_ssm: str | None = None
    attribute_mapping: dict[str, str] | None = None
    group_mapping: dict[str, str] | None = None
    default_teams: list[str] | None = None
    jit_provisioning: bool = True


@dataclass
class EmailTemplateConfig:
    """Configuration for Cognito email templates.

    Configures the invitation email sent to new users created via AdminCreateUser.
    Supports placeholders: {username} for email, {####} for temporary password.

    Attributes:
        invitation_subject: Subject line for invitation emails
        invitation_body: Body template for invitation emails (must contain {####} placeholder)
    """

    invitation_subject: str
    invitation_body: str


# Default email template values
DEFAULT_INVITATION_SUBJECT = "Welcome to Media Lake - Your Account Details"
DEFAULT_INVITATION_BODY = """Hello,

Your Media Lake account has been created.

Username: {username}
Temporary Password: {####}

Please log in and change your password on first access.

Best regards,
The Media Lake Team"""


@dataclass
class AuthStackProps:
    """Properties for AuthStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        custom_domain_name: Custom domain for production OAuth callbacks (optional)
        include_localhost_urls: Include localhost callback URLs (default: False for prod)
        initial_user: Configuration for the initial user to create (optional)
        email_template: Configuration for email templates (optional, uses defaults if not provided)
        federated_idps: Enterprise SAML/OIDC identity providers to register (optional)
    """

    environment: str
    resource_prefix: str
    custom_domain_name: str | None = None
    include_localhost_urls: bool | None = None  # Auto-determined if not set
    initial_user: InitialUserConfig | None = None
    email_template: EmailTemplateConfig | None = None
    log_retention: logs.RetentionDays | None = None
    federated_idps: list[FederatedIdPProps] | None = None
    # MFA mode for the user pool: "off" | "optional" (default) | "required".
    # Optional keeps TOTP available without forcing it on users.
    mfa: str = "optional"
    # Minimum password length for the pool; Cognito sizes the initial temporary
    # password from it. Set per environment by cognito.password_min_length.
    password_min_length: int = 14
    # REGIONAL WAF WebACL on the user pool (sign-in / token / hosted UI endpoints).
    waf_enabled: bool = True
    waf_rate_limit_per_5min: int = Edge.COGNITO_RATE_LIMIT_PER_5MIN
    waf_logging_enabled: bool = True
    waf_log_retention_days: int = Edge.DEFAULT_WAF_LOG_RETENTION_DAYS


class AuthStack(Stack):
    """CDK Stack for Media Lake authentication infrastructure."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AuthStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props  # Store for use in other methods

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create Pre-Token-Generation Lambda
        pre_token_gen_lambda = self._create_pre_token_gen_lambda()

        # Create Custom Message Lambda for email/SMS customization
        custom_message_lambda = self._create_custom_message_lambda()

        # Create Cognito User Pool with email template configuration
        user_pool = self._create_user_pool(
            pre_token_gen_lambda, custom_message_lambda, props.email_template
        )

        # Rate-limit and IP-reputation filter the user pool's public endpoints.
        self._user_pool_web_acl: wafv2.CfnWebACL | None = None
        if props.waf_enabled:
            self._user_pool_web_acl = self._create_user_pool_waf(user_pool)

        # Register enterprise federation IdP(s) on the pool. Must be
        # created BEFORE the app client so the client can list them in
        # supported_identity_providers and depend on them (CDK ordering).
        idp_providers = self._create_identity_providers(user_pool)

        # Create the JIT provisioning Lambda + wire it to the PostConfirmation and
        # PostAuthentication triggers. Only when at least one IdP is
        # configured — no federation IdPs means no JIT surface (no regression).
        if idp_providers:
            self._create_jit_provisioning_lambda(user_pool)

        # Create User Pool Client with optional production callback URLs
        user_pool_client = self._create_user_pool_client(
            user_pool, props.custom_domain_name, idp_providers
        )

        # Create User Pool Domain for OAuth
        user_pool_domain = self._create_user_pool_domain(user_pool)

        # Create Identity Pool
        identity_pool = self._create_identity_pool(user_pool, user_pool_client)

        # Agents machine clients and their platform secrets
        self._create_agents_clients(user_pool)
        # The external MCP clients' public client
        external_mcp_client = self._create_external_mcp_client(user_pool, user_pool_client)

        # Media Lake's style for the hosted sign-in pages, one per client that shows
        # them. The domain serves managed login, where a client with no style has no
        # pages, so the domain waits for these: an upgrade never leaves a gap.
        for name, client in (("Web", user_pool_client), ("ExternalMcp", external_mcp_client)):
            branding = add_managed_login_branding(
                self, f"{name}ManagedLoginBranding", user_pool=user_pool, client=client
            )
            user_pool_domain.node.add_dependency(branding)

        # NOTE: Initial user provisioning has been moved to InitialUserStack
        # which deploys AFTER UIStack. This ensures the Custom Message Lambda
        # can read the CloudFront domain from SSM and include the login URL
        # in the welcome email.

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters(user_pool, user_pool_client, user_pool_domain, identity_pool)

        # Output configuration values for frontend
        self._create_outputs(user_pool, user_pool_client, user_pool_domain, identity_pool)

    def _create_user_pool_waf(self, user_pool: cognito.UserPool) -> wafv2.CfnWebACL:
        """REGIONAL WebACL associated with the user pool.

        Cognito's own threat protection (PLUS plan) scores individual sign-ins; it
        does not cap request volume. Without a WebACL the InitiateAuth, token,
        hosted-UI and ForgotPassword endpoints accept unlimited traffic from one
        source (credential stuffing, email/SMS pumping). A user-pool ACL is REGIONAL
        and lives in the pool's own region, unlike the CloudFront ACL.

        Password reset and password change are not limited here: they reach Cognito
        from the Media Lake API's Lambdas, so every user's requests share a few source
        IPs. Their per-client limit is on the CloudFront ACL
        (``Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN``), which sees the real client IP.
        The rate rule answers 429 with a Cognito-shaped ``TooManyRequestsException``
        body, which the SDK surfaces as "too many attempts" instead of a bare 403.
        """
        props = self._props
        web_acl = wafv2.CfnWebACL(
            self,
            "UserPoolWebAcl",
            name=Edge.cognito_waf_acl_name(props.resource_prefix, props.environment),
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            scope="REGIONAL",
            visibility_config=waf_rules.web_acl_visibility(
                f"{props.resource_prefix}-{props.environment}-cognito-waf"
            ),
            custom_response_bodies=waf_rules.cognito_throttle_response_bodies(),
            rules=[
                waf_rules.ip_reputation_rule(1),
                waf_rules.rate_limit_rule(
                    "CognitoRateLimit",
                    2,
                    props.waf_rate_limit_per_5min,
                    block_response=waf_rules.cognito_throttle_response(),
                ),
            ],
        )
        wafv2.CfnWebACLAssociation(
            self,
            "UserPoolWebAclAssociation",
            resource_arn=user_pool.user_pool_arn,
            web_acl_arn=web_acl.attr_arn,
        )
        if props.waf_logging_enabled:
            log_group = logs.LogGroup(
                self,
                "UserPoolWafLogGroup",
                log_group_name=Edge.cognito_waf_log_group_name(
                    props.resource_prefix, props.environment
                ),
                retention=CloudWatch.days_to_retention(props.waf_log_retention_days),
                removal_policy=RemovalPolicy.DESTROY,
            )
            wafv2.CfnLoggingConfiguration(
                self,
                "UserPoolWafLogging",
                resource_arn=web_acl.attr_arn,
                log_destination_configs=[log_group.log_group_arn],
            )
        return web_acl

    def _create_pre_token_gen_lambda(self) -> lambda_.Function:
        """Create the Pre-Token-Generation Lambda function.

        Uses LambdaFactory.public_function (non-VPC, no shared-utils layer)
        since AuthStack deploys before LayerBuildStack layers are available.
        """
        from pathlib import Path

        from config import ConfigManager
        from constructs.compute import LambdaFactory, LambdaFactoryProps
        from constructs.compute.lambda_profiles import LambdaProfiles

        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(self._props.environment)
        _rp = _cfg.deployment.resource_prefix

        users_table_name = ResourceNames.table_name("users", self._props.environment, _rp)
        permissions_table_name = ResourceNames.table_name(
            "permissions", self._props.environment, _rp
        )
        # The tenant CONFIG row (status) lives in the config table
        # (TenantRepository uses TENANTS_TABLE_NAME = the config table). The
        # pre-token Lambda reads it to gate suspended tenants.
        tenants_table_name = ResourceNames.table_name("config", self._props.environment, _rp)
        # Teams' per-member row (TENANT#t#USER#u / TEAMS): the user's active teams
        # in the active tenant. Cognito groups are not read (shared by every tenant).
        teams_table_name = ResourceNames.table_name("teams", self._props.environment, _rp)

        factory = LambdaFactory(
            self,
            "PreTokenGenFactory",
            props=LambdaFactoryProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name="none",
            ),
        )

        construct = factory.public_function(
            "PreTokenGenFn",
            entry="backend/src/auth/pre_token_gen",
            function_name="pre-token-gen",
            description="Adds custom claims (tenant_id, teams, permissions) to Cognito tokens",
            include_shared_utilities_layer=True,
            environment_variables={
                "USERS_TABLE_NAME": users_table_name,
                "PERMISSIONS_TABLE_NAME": permissions_table_name,
                "TENANTS_TABLE_NAME": tenants_table_name,
                "TEAMS_TABLE_NAME": teams_table_name,
            },
            # One full vCPU, for CPU rather than footprint. Every sign-in and token
            # refresh waits on this trigger inside Cognito's RespondToAuthChallenge,
            # and it was measured cold on almost every sign-in on a test deployment (~1.1 s Init +
            # ~0.9 s handler at 512 MB, ~0.29 vCPU). Its cold path — imports and boto3
            # client construction — is single-threaded CPU work. The 35 s timeout is
            # the API profile's, unchanged; Cognito abandons a trigger after 5 s.
            profile=LambdaProfiles.custom(
                "pre-token-gen",
                memory_size_mb=1769,
                timeout_seconds=35,
                description="Cognito pre-token trigger - one full vCPU",
            ),
        )

        fn = construct.function

        # Grant read-only access to the Users table: GetItem for the ACTIVE_TENANT
        # pointer and Query for the sole-membership auto-bind — the
        # Lambda reads MEMBERSHIP#TENANT# records to bind a single-tenant user's one
        # membership when no ACTIVE_TENANT pointer exists. The Lambda no longer
        # writes (default-tenant fabrication removed), so it stays
        # read-only on both tables (least privilege).
        # BatchGetItem: the membership row that confirms the ACTIVE_TENANT pointer
        # rides in the same batch as the tenant status and grant rows. BatchGetItem
        # needs the action on EVERY table in the request, so without it here the
        # whole batch is denied and token issuance fails for every user with a
        # pointer.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query", "dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{users_table_name}",
                ],
            )
        )

        # Grant read access to the Permissions table for resolved team permissions
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{permissions_table_name}",
                ],
            )
        )

        # Read-only access to the config table for the tenant CONFIG
        # status row (suspension propagation). BatchGetItem, not GetItem: the
        # status is read in the same one batch as the grant rows. Least privilege:
        # that one read action only.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{tenants_table_name}",
                ],
            )
        )

        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{teams_table_name}",
                ],
            )
        )

        return fn

    def _create_custom_message_lambda(self) -> lambda_.Function:
        """Create the Custom Message Lambda function for email/SMS customization.

        Configures the Lambda with the CloudFront domain SSM parameter path so it can
        read the CloudFront URL at runtime and include it in welcome/reset emails.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-custom-message"

        log_group = logs.LogGroup(
            self,
            "CustomMessageLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # SSM parameter path for CloudFront domain (written by UserInterfaceStack)
        cloudfront_domain_ssm_param = SSMPaths.cloudfront_domain(
            self._props.resource_prefix, self._props.environment
        )

        fn = lambda_.Function(
            self,
            "CustomMessageLambda",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="handler.handler",
            code=lambda_.Code.from_asset("backend/src/auth/custom_message"),
            timeout=Duration.seconds(30),
            description="Customizes Cognito email and SMS messages for different trigger sources",
            log_group=log_group,
            environment={
                "CLOUDFRONT_DOMAIN_SSM_PARAM": cloudfront_domain_ssm_param,
            },
        )

        # Grant permission to read the CloudFront domain from SSM Parameter Store
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter{cloudfront_domain_ssm_param}"
                ],
            )
        )

        return fn

    def _create_user_pool(
        self,
        pre_token_gen_lambda: lambda_.Function,
        custom_message_lambda: lambda_.Function,
        email_template: EmailTemplateConfig | None = None,
    ) -> cognito.UserPool:
        """Create Cognito User Pool with password policies, triggers, and email templates.

        Args:
            pre_token_gen_lambda: Lambda function for pre-token generation trigger
            custom_message_lambda: Lambda function for custom message trigger
            email_template: Optional email template configuration for invitation emails

        Returns:
            The created Cognito User Pool
        """
        # Use defaults if no custom template provided
        invitation_subject = DEFAULT_INVITATION_SUBJECT
        invitation_body = DEFAULT_INVITATION_BODY

        if email_template:
            invitation_subject = email_template.invitation_subject
            invitation_body = email_template.invitation_body

        user_pool = cognito.UserPool(
            self,
            "MediaLakeUserPool",
            user_pool_name=f"{self._props.resource_prefix}-{self._props.environment}-user-pool",
            # Invite-only identity model. Users are provisioned solely via
            # AdminCreateUser (invite flow) + the deploy-time bootstrap seed; there
            # is intentionally NO self-signup path and NO post_confirmation trigger
            # (the dead auto-assign handler that fabricated a `default` membership
            # was retired). Bootstrap is the sole auto-provisioner.
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(
                email=True,
                username=False,
            ),
            # "Person@Example.com" and "person@example.com" are the same account for
            # sign-in and password reset. Cognito fixes this when the pool is created,
            # so changing it replaces the pool (and with it every user).
            sign_in_case_sensitive=False,
            auto_verify=cognito.AutoVerifiedAttrs(
                email=True,
            ),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(
                    required=True,
                    mutable=True,
                ),
                fullname=cognito.StandardAttribute(
                    required=False,
                    mutable=True,
                ),
            ),
            custom_attributes={
                "tenant_id": cognito.StringAttribute(
                    mutable=True,
                    max_len=256,
                ),
                "role": cognito.StringAttribute(
                    mutable=True,
                    max_len=256,
                ),
                "permissions": cognito.StringAttribute(
                    mutable=True,
                    max_len=2048,
                ),
                "teams": cognito.StringAttribute(
                    mutable=True,
                    max_len=2048,
                ),
                # Informational federation provenance ("which IdP
                # federated this user"). This is the ONLY new authz-visible claim
                # federation adds and it is NEVER an authorization input — authz reads
                # tenant_id/permissions/teams only. ⚠️ Cognito custom attributes
                # cannot be removed or resized once created on a live pool; dev/test
                # pools use removal_policy=DESTROY so this is low-risk (same
                # permanence tradeoff accepted for custom:teams).
                "idp_source": cognito.StringAttribute(
                    mutable=True,
                    max_len=256,
                ),
                # TRANSIENT carrier for the external IdP group assertion.
                # An IdP's SAML/OIDC group claim only reaches the JIT trigger if the
                # provider's attribute_mapping lands it in a *declared* pool attribute;
                # this is that attribute. The JIT handler reads it purely as an INPUT
                # to the platform-owned group_mapping (external group → Media Lake
                # team) and it is NEVER an authorization output — resolved teams
                # surface via custom:teams, and the authorizer never reads
                # custom:idp_groups. (This satisfies the Dev Notes intent — no raw
                # IdP-groups *authz* claim — while giving the group→team mapping a
                # real path to the trigger; without it the mapping is dead in a
                # deployed pool and every federated user silently falls back to
                # default_teams.) Sized like teams/permissions for long group lists.
                "idp_groups": cognito.StringAttribute(
                    mutable=True,
                    max_len=2048,
                ),
            },
            password_policy=cognito.PasswordPolicy(
                min_length=self._props.password_min_length,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
                temp_password_validity=Duration.days(7),
            ),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            removal_policy=RemovalPolicy.DESTROY,
            # MFA mode is per-environment (default OPTIONAL): TOTP is available
            # but not forced on users. cdk-nag AwsSolutions-COG2 asks for
            # REQUIRED; OPTIONAL is a deliberate product choice (see nag.py).
            mfa=_MFA_MODES[self._props.mfa],
            mfa_second_factor=cognito.MfaSecondFactor(
                sms=False,
                otp=True,
            ),
            lambda_triggers=cognito.UserPoolTriggers(
                custom_message=custom_message_lambda,
            ),
            # Configure invitation email template for AdminCreateUser
            user_invitation=cognito.UserInvitationConfig(
                email_subject=invitation_subject,
                email_body=invitation_body,
            ),
            # Enable Cognito Plus feature plan with full threat protection
            feature_plan=cognito.FeaturePlan.PLUS,
            standard_threat_protection_mode=cognito.StandardThreatProtectionMode.FULL_FUNCTION,
        )

        # Add pre-token generation trigger with V2_0 for claimsAndScopeOverrideDetails
        user_pool.add_trigger(
            cognito.UserPoolOperation.PRE_TOKEN_GENERATION_CONFIG,
            pre_token_gen_lambda,
            cognito.LambdaVersion.V2_0,
        )

        return user_pool

    def _create_user_pool_client(
        self,
        user_pool: cognito.UserPool,
        custom_domain: str | None = None,
        idp_providers: list[cognito.IUserPoolIdentityProvider] | None = None,
    ) -> cognito.UserPoolClient:
        """Create User Pool Client with OAuth flows.

        ``idp_providers`` are the registered enterprise SAML/OIDC
        providers. When present, the client's ``supported_identity_providers``
        lists ``COGNITO`` (preserving username/password Hosted UI for bootstrap /
        invited users) PLUS one ``.custom(idpName)`` per provider, and the client
        is made to depend on each provider so CDK creates it after its providers.
        """
        # Determine if localhost URLs should be included
        # Default: include in dev/staging, exclude in prod
        props = self._props
        include_localhost = props.include_localhost_urls
        if include_localhost is None:
            include_localhost = props.environment != "prod"

        # Build callback and logout URLs
        callback_urls: list[str] = []
        logout_urls: list[str] = []

        # Only include localhost URLs in non-production environments
        if include_localhost:
            callback_urls.extend(
                [
                    "http://localhost:5173/auth/callback",
                    "http://localhost:3000/auth/callback",
                ]
            )
            logout_urls.extend(
                [
                    "http://localhost:5173/",
                    "http://localhost:3000/",
                ]
            )

        # Add production URLs if custom domain is provided
        if custom_domain:
            callback_urls.append(f"https://{custom_domain}/auth/callback")
            logout_urls.append(f"https://{custom_domain}/")

        # Ensure at least one URL is present (required by Cognito)
        if not callback_urls:
            raise ValueError(
                "At least one callback URL is required. "
                "Provide custom_domain_name or set include_localhost_urls=True"
            )

        # Build the supported-identity-provider list: COGNITO always (username/
        # password Hosted UI for bootstrap + invited users) plus each configured
        # enterprise IdP. When no IdPs are configured, omit the arg so
        # Cognito keeps its default ([COGNITO]) — no behavioral change.
        supported_idps: list[cognito.UserPoolClientIdentityProvider] | None = None
        if idp_providers:
            supported_idps = [cognito.UserPoolClientIdentityProvider.COGNITO]
            # Provider names are the configured idp_id values (concrete strings —
            # provider.provider_name is a CDK token, so source names from props).
            for idp_cfg in self._props.federated_idps or []:
                supported_idps.append(cognito.UserPoolClientIdentityProvider.custom(idp_cfg.idp_id))

        client = cognito.UserPoolClient(
            self,
            "MediaLakeUserPoolClient",
            user_pool=user_pool,
            user_pool_client_name=f"{self._props.resource_prefix}-{self._props.environment}-web-client",
            generate_secret=False,  # Public client for SPA
            auth_flows=cognito.AuthFlow(
                user_password=True,
                user_srp=True,
            ),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(
                    authorization_code_grant=True,
                    implicit_code_grant=False,
                ),
                scopes=[
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.PROFILE,
                ],
                callback_urls=callback_urls,
                logout_urls=logout_urls,
            ),
            supported_identity_providers=supported_idps,
            # Without an explicit list a client may read and WRITE every
            # attribute, so any signed-in user could call UpdateUserAttributes
            # with their own access token and set custom:tenant_id, role,
            # permissions or teams. Writes are limited to profile fields and
            # the federation carriers; the platform attributes are read-only.
            read_attributes=cognito.ClientAttributes()
            .with_standard_attributes(
                email=True,
                email_verified=True,
                fullname=True,
                given_name=True,
                family_name=True,
            )
            .with_custom_attributes(
                *sorted(PROTECTED_CUSTOM_ATTRIBUTES), *FEDERATION_CUSTOM_ATTRIBUTES
            ),
            write_attributes=cognito.ClientAttributes()
            .with_standard_attributes(
                email=True,
                fullname=True,
                given_name=True,
                family_name=True,
            )
            .with_custom_attributes(*FEDERATION_CUSTOM_ATTRIBUTES),
            prevent_user_existence_errors=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
        )

        # The client must be created after its identity providers (CDK ordering).
        for idp in idp_providers or []:
            client.node.add_dependency(idp)

        return client

    def _create_identity_providers(
        self, user_pool: cognito.UserPool
    ) -> list[cognito.IUserPoolIdentityProvider]:
        """Register enterprise SAML/OIDC identity providers on the pool.

        One ``UserPoolIdentityProviderSaml`` or ``UserPoolIdentityProviderOidc`` per
        configured IdP. Each provider's ``attribute_mapping`` maps IdP-asserted
        attributes → Cognito attributes (at minimum ``email``; include the external
        group claim so JIT can read it). OIDC client secrets are read from SSM /
        Secrets Manager at synth time and never inlined.

        Federation via the Hosted UI works on the existing Cognito-prefix domain —
        no custom OAuth/ACM domain is required for this story.

        Returns the created providers (empty list when none are configured, which
        leaves the app client on its default ``[COGNITO]`` — no regression).
        """
        idps = self._props.federated_idps or []
        providers: list[cognito.IUserPoolIdentityProvider] = []

        for idp in idps:
            attr_map = self._build_attribute_mapping(idp.attribute_mapping or {})

            if idp.type == "SAML":
                if not idp.metadata_url:
                    raise ValueError(f"SAML IdP '{idp.idp_id}' requires metadata_url")
                provider: cognito.IUserPoolIdentityProvider = cognito.UserPoolIdentityProviderSaml(
                    self,
                    f"IdP{idp.idp_id}",
                    user_pool=user_pool,
                    name=idp.idp_id,
                    metadata=cognito.UserPoolIdentityProviderSamlMetadata.url(idp.metadata_url),
                    attribute_mapping=attr_map,
                )
            elif idp.type == "OIDC":
                if not (idp.issuer and idp.client_id and idp.client_secret_ssm):
                    raise ValueError(
                        f"OIDC IdP '{idp.idp_id}' requires issuer, client_id, client_secret_ssm"
                    )
                # Read the client secret from SSM at synth time (never inline). The
                # value is resolved by CloudFormation from the SSM parameter, so the
                # literal secret never appears in source or the template.
                client_secret = ssm.StringParameter.value_for_string_parameter(
                    self, idp.client_secret_ssm
                )
                provider = cognito.UserPoolIdentityProviderOidc(
                    self,
                    f"IdP{idp.idp_id}",
                    user_pool=user_pool,
                    name=idp.idp_id,
                    client_id=idp.client_id,
                    client_secret=client_secret,
                    issuer_url=idp.issuer,
                    attribute_mapping=attr_map,
                    scopes=["openid", "email", "profile"],
                )
            else:
                raise ValueError(
                    f"IdP '{idp.idp_id}' has unsupported type '{idp.type}' (SAML|OIDC only)"
                )

            providers.append(provider)

        return providers

    def _build_attribute_mapping(self, mapping: dict[str, str]) -> cognito.AttributeMapping:
        """Translate a config ``attribute_mapping`` into a ``cognito.AttributeMapping``.

        Config keys are Cognito attribute names (``email``, ``custom:idp_source``,
        etc.); values are the IdP assertion attribute names. Standard attributes are
        wired to their ``ProviderAttribute.other(...)`` source; ``custom:*`` targets
        go into the ``custom`` bag. ``email`` is always ensured (Cognito requires a
        usable email for the auto-created federated user).
        """
        standard: dict[str, cognito.ProviderAttribute] = {}
        custom: dict[str, cognito.ProviderAttribute] = {}

        for cognito_attr, idp_attr in mapping.items():
            source = cognito.ProviderAttribute.other(idp_attr)
            if cognito_attr.startswith("custom:"):
                name = cognito_attr.removeprefix("custom:")
                if name not in FEDERATION_CUSTOM_ATTRIBUTES:
                    # An IdP must not be able to assert tenant scope or grants,
                    # and the app client cannot write anything else anyway.
                    raise ValueError(
                        f"attribute_mapping may not target {cognito_attr!r}; "
                        f"allowed custom targets: "
                        f"{', '.join('custom:' + a for a in FEDERATION_CUSTOM_ATTRIBUTES)}"
                    )
                custom[cognito_attr] = source
            elif cognito_attr == "email":
                standard["email"] = source
            elif cognito_attr in ("given_name", "givenName", "family_name", "familyName"):
                # Map both snake and camel spellings onto the RAC-agnostic setters.
                if "given" in cognito_attr:
                    standard["given_name"] = source
                else:
                    standard["family_name"] = source
            elif cognito_attr in ("fullname", "name"):
                standard["fullname"] = source
            else:
                raise ValueError(
                    f"attribute_mapping target {cognito_attr!r} is not supported; use email, "
                    "given_name, family_name, fullname or a federation custom attribute"
                )

        # Always ensure email is mapped (federated users need a usable email).
        if "email" not in standard:
            standard["email"] = cognito.ProviderAttribute.other("email")

        return cognito.AttributeMapping(**standard, custom=custom or None)

    def _create_jit_provisioning_lambda(self, user_pool: cognito.UserPool) -> lambda_.Function:
        """Create the JIT-provisioning Lambda and wire it to federated triggers.

        Topology (verified decision — recorded in the story completion notes): the
        handler is attached to BOTH ``PostConfirmation`` (fires on a user's FIRST
        federated sign-in, when the pool ``sub`` first exists) and
        ``PostAuthentication`` (fires on subsequent sign-ins, for idempotent
        re-sync). Cognito's ``PostAuthentication`` trigger does NOT fire on first
        federated login, so PostConfirmation is required to provision first-time
        users; the single handler is idempotent (conditional writes) so wiring both
        is safe.

        This is a NEW write-capable Lambda — the pre-token Lambda stays read-only.
        It writes the tenant membership (role viewer) and stamps
        ``custom:idp_source``. IdP group mapping is not applied yet; it never writes Cognito groups.

        Uses ``public_function`` (non-VPC, shared-utils layer bundled) exactly like
        the pre-token Lambda, since AuthStack deploys before the layer stacks.
        """
        import json
        from pathlib import Path

        from config import ConfigManager
        from constructs.compute import LambdaFactory, LambdaFactoryProps

        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(self._props.environment)
        _rp = _cfg.deployment.resource_prefix

        users_table_name = ResourceNames.table_name("users", self._props.environment, _rp)

        # Serialize the IdP config the JIT handler needs at runtime (tenant_id,
        # jit_provisioning) keyed by provider name. Secrets are NEVER included.
        idp_runtime_config = {
            idp.idp_id: {
                "tenant_id": idp.tenant_id,
                "jit_provisioning": idp.jit_provisioning,
            }
            for idp in (self._props.federated_idps or [])
        }

        factory = LambdaFactory(
            self,
            "JitProvisioningFactory",
            props=LambdaFactoryProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name="none",
            ),
        )

        construct = factory.public_function(
            "JitProvisioningFn",
            entry="backend/src/auth/post_authentication",
            function_name="jit-provisioning",
            description="JIT-provisions federated users: tenant membership and IdP provenance",
            include_shared_utilities_layer=True,
            environment_variables={
                "USERS_TABLE_NAME": users_table_name,
                "IDP_CONFIG_JSON": json.dumps(idp_runtime_config),
            },
        )

        fn = construct.function

        # IAM (least privilege): the JIT Lambda writes the tenant membership
        # (conditional PutItem) and reads to check idempotency (Query/GetItem) on the
        # Users table only. Scope to the specific table ARN.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:GetItem",
                    "dynamodb:Query",
                ],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{users_table_name}",
                ],
            )
        )

        # Stamp custom:idp_source on the federated user.
        #
        # IMPORTANT — dependency-cycle avoidance: this Lambda is a pool trigger, so
        # the pool depends on the Lambda (and its role). Referencing
        # ``user_pool.user_pool_arn`` here (an Fn::GetAtt on the pool) would create a
        # role→pool→Lambda→role cycle that makes the template undeployable. We instead
        # scope to a constructed user-pool ARN pattern in this account/region (all
        # pools in-account/region — still far tighter than "*", and the only pool in
        # this stack is ours). This is the standard pattern for trigger Lambdas that
        # need Admin* on their own pool.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    # Stamp custom:idp_source (informational provenance, AC #3d).
                    "cognito-idp:AdminUpdateUserAttributes",
                ],
                resources=[f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/*"],
            )
        )

        # Wire the handler to BOTH federated triggers (see method docstring).
        user_pool.add_trigger(cognito.UserPoolOperation.POST_CONFIRMATION, fn)
        user_pool.add_trigger(cognito.UserPoolOperation.POST_AUTHENTICATION, fn)

        return fn

    def _create_user_pool_domain(self, user_pool: cognito.UserPool) -> cognito.UserPoolDomain:
        """Create User Pool Domain for OAuth flows.

        The prefix carries the account for the same reason an S3 bucket name does: a Cognito
        domain prefix is unique across every AWS account, so ``{prefix}-{env}`` alone collides
        with every other deployment sharing this resource prefix and environment.

        This used to fall back to an account-less prefix when ``self.account`` was an
        unresolved token, reasoning that it "only affects local synth — real deploys always
        have a concrete account". The premise is right and is exactly why the fallback should
        not exist: if a real deploy always has the account, then an account-less prefix can
        only be produced by a synth that could never deploy, so the fallback protected nothing
        and let a synth gate pass on a name that would have collided. Refused instead, with
        the remedy named — including ``MEDIALAKE_SYNTH_ACCOUNT`` for a credential-less synth,
        which qualifies the name without making the stack environment-specific.
        """
        from constants import SYNTH_ACCOUNT_ENV_VAR, naming_account

        account = naming_account(self.account)
        if not account:
            raise ValueError(
                f"Cannot name the Cognito user-pool domain for "
                f"{self._props.resource_prefix}-{self._props.environment}: the account is an "
                "unresolved CDK token. A Cognito domain prefix is unique across ALL AWS "
                "accounts, so a prefix without it collides with every other deployment using "
                "this resource prefix and environment. A deploy resolves this from "
                f"credentials; a credential-less synth should set {SYNTH_ACCOUNT_ENV_VAR} to "
                "a placeholder."
            )
        domain_prefix = f"{self._props.resource_prefix}-{self._props.environment}-{account[:7]}"

        return cognito.UserPoolDomain(
            self,
            "MediaLakeUserPoolDomain",
            user_pool=user_pool,
            cognito_domain=cognito.CognitoDomainOptions(
                domain_prefix=domain_prefix,
            ),
            # Managed login (version 2), styled per client by
            # ``add_managed_login_branding``; the classic hosted UI takes a logo and a
            # few colours only. It needs the Essentials or Plus plan (the pool is Plus).
            managed_login_version=cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
        )

    def _create_identity_pool(
        self, user_pool: cognito.UserPool, user_pool_client: cognito.UserPoolClient
    ) -> cognito.CfnIdentityPool:
        """Create Cognito Identity Pool linked to User Pool."""
        identity_pool = cognito.CfnIdentityPool(
            self,
            "MediaLakeIdentityPool",
            identity_pool_name=f"{self._props.resource_prefix}_{self._props.environment}_identity_pool",
            allow_unauthenticated_identities=False,
            cognito_identity_providers=[
                cognito.CfnIdentityPool.CognitoIdentityProviderProperty(
                    client_id=user_pool_client.user_pool_client_id,
                    provider_name=user_pool.user_pool_provider_name,
                )
            ],
        )

        # Create authenticated role
        authenticated_role = iam.Role(
            self,
            "CognitoAuthenticatedRole",
            assumed_by=iam.FederatedPrincipal(
                "cognito-identity.amazonaws.com",
                conditions={
                    "StringEquals": {
                        "cognito-identity.amazonaws.com:aud": identity_pool.ref,
                    },
                    "ForAnyValue:StringLike": {
                        "cognito-identity.amazonaws.com:amr": "authenticated",
                    },
                },
                assume_role_action="sts:AssumeRoleWithWebIdentity",
            ),
            description="Role for authenticated Cognito users",
        )

        # Attach role to identity pool
        cognito.CfnIdentityPoolRoleAttachment(
            self,
            "IdentityPoolRoleAttachment",
            identity_pool_id=identity_pool.ref,
            roles={
                "authenticated": authenticated_role.role_arn,
            },
        )

        return identity_pool

    #: The agents platform clients (key, scope).
    AGENTS_CLIENTS: tuple[tuple[str, str], ...] = (
        ("runtime", "runtime"),
        ("gateway", "gateway"),
        ("external-gateway", "external-gateway"),
    )

    def _create_agents_clients(self, user_pool: cognito.UserPool) -> None:
        """The agents resource server, its three machine clients and their secrets.

        Each client is confidential, ``client_credentials`` only, with one scope
        and one-hour access tokens. Each secret is created holding a constant
        generated placeholder (no ``SecretString`` in the template, and a
        generator that never changes, so no stack update rewrites it); the
        client-secret copy custom resource then writes the client's secret into
        it on Create, and again only when the client or the secret is replaced.
        Client ids and secret ARNs go to SSM. The secrets' resource policies are
        set in the agents stack once their readers exist.
        """
        from constructs.compute import LambdaFactory, LambdaFactoryProps
        from constructs.compute.custom_resource_provider import (
            CustomResourceProvider,
            CustomResourceProviderProps,
        )

        prefix, env = self._props.resource_prefix, self._props.environment
        scopes = {
            scope: cognito.ResourceServerScope(
                scope_name=scope, scope_description=f"Agents {scope} calls"
            )
            for _, scope in self.AGENTS_CLIENTS
        }
        server = user_pool.add_resource_server(
            "AgentsResourceServer",
            identifier=f"{prefix}-{env}-agents",
            user_pool_resource_server_name=f"{prefix}-{env}-agents",
            scopes=list(scopes.values()),
        )

        factory = LambdaFactory(
            self,
            "AgentsClientSecretCopyFactory",
            props=LambdaFactoryProps(
                environment=env,
                resource_prefix=prefix,
                event_bus_name="none",
            ),
        )
        copy_fn = factory.public_function(
            "AgentsClientSecretCopyFn",
            entry=str(
                Path(__file__).resolve().parents[1]
                / "custom_resources"
                / "agents_client_secret_copy"
            ),
            function_name="agents-client-secret-copy",
            description="Copies the agents Cognito client secrets into their platform secrets",
        ).function
        provider = CustomResourceProvider(
            self,
            "AgentsClientSecretCopyProvider",
            props=CustomResourceProviderProps(
                handler=copy_fn, removal_policy=RemovalPolicy.DESTROY
            ),
        )
        copy_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeAgentsClients",
                actions=["cognito-idp:DescribeUserPoolClient"],
                resources=[user_pool.user_pool_arn],
            )
        )

        secret_arns: list[str] = []
        for key, scope in self.AGENTS_CLIENTS:
            construct_key = "".join(part.title() for part in key.split("-"))
            client = user_pool.add_client(
                f"Agents{construct_key}Client",
                user_pool_client_name=f"{prefix}-{env}-agents-{key}",
                generate_secret=True,
                o_auth=cognito.OAuthSettings(
                    flows=cognito.OAuthFlows(client_credentials=True),
                    scopes=[cognito.OAuthScope.resource_server(server, scopes[scope])],
                ),
                auth_flows=cognito.AuthFlow(),
                access_token_validity=Duration.hours(1),
                prevent_user_existence_errors=True,
                supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            )
            secret = secretsmanager.Secret(
                self,
                f"Agents{construct_key}ClientSecret",
                secret_name=f"{prefix}-{env}-agents-{key}-client",
                description=f"Client secret of the {prefix}-{env}-agents-{key} Cognito client",
                removal_policy=RemovalPolicy.DESTROY,
                # A constant placeholder; the copy resource writes the real value.
                generate_secret_string=secretsmanager.SecretStringGenerator(
                    exclude_punctuation=True, password_length=32
                ),
            )
            copy = CustomResource(
                self,
                f"Agents{construct_key}ClientSecretCopy",
                service_token=provider.service_token,
                resource_type="Custom::AgentsClientSecretCopy",
                properties={
                    "UserPoolId": user_pool.user_pool_id,
                    "ClientId": client.user_pool_client_id,
                    "SecretArn": secret.secret_arn,
                    # The gateway clients' secrets are read by AgentCore OAuth2
                    # credential providers by jsonKey; the runtime
                    # client's stays the plain value its readers expect.
                    **({"JsonKey": "clientSecret"} if key != "runtime" else {}),
                },
            )
            copy.node.add_dependency(secret)
            secret_arns.append(secret.secret_arn)
            ssm.StringParameter(
                self,
                f"Agents{construct_key}ClientIdParam",
                parameter_name=SSMPaths.agents_client_id(prefix, env, key),
                string_value=client.user_pool_client_id,
                description=f"Cognito client id of the agents {key} client",
            )
            ssm.StringParameter(
                self,
                f"Agents{construct_key}ClientSecretArnParam",
                parameter_name=SSMPaths.agents_client_secret_arn(prefix, env, key),
                string_value=secret.secret_arn,
                description=f"ARN of the agents {key} client's platform secret",
            )

        copy_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteAgentsClientSecrets",
                actions=["secretsmanager:PutSecretValue"],
                resources=secret_arns,
            )
        )

    def _create_external_mcp_client(
        self, user_pool: cognito.UserPool, browser_client: cognito.UserPoolClient
    ) -> cognito.UserPoolClient:
        """The public client MCP clients sign in with: no secret,
        authorization code with PKCE, the constant callback list, 1-hour access
        and ID tokens and 7-day refresh tokens (the external run's cap). Same
        identity providers as the browser client. Cognito issues a refresh token
        on the authorization code grant, so offline_access is not a scope here.
        """
        from constants import AgentsServiceConstants

        prefix, env = self._props.resource_prefix, self._props.environment
        providers = [cognito.UserPoolClientIdentityProvider.COGNITO]
        for idp_cfg in self._props.federated_idps or []:
            providers.append(cognito.UserPoolClientIdentityProvider.custom(idp_cfg.idp_id))
        client = user_pool.add_client(
            "ExternalMcpClient",
            user_pool_client_name=f"{prefix}-{env}-external-mcp-client",
            generate_secret=False,
            auth_flows=cognito.AuthFlow(),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
                callback_urls=list(AgentsServiceConstants.EXTERNAL_CLIENT_CALLBACK_URLS),
            ),
            supported_identity_providers=providers,
            prevent_user_existence_errors=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(7),
        )
        # Built after the browser client, so after its identity providers.
        client.node.add_dependency(browser_client)
        ssm.StringParameter(
            self,
            "ExternalMcpClientIdParam",
            parameter_name=SSMPaths.agents_client_id(prefix, env, "external-mcp"),
            string_value=client.user_pool_client_id,
            description="Cognito client id of the external MCP clients' public client",
        )
        return client

    def _create_ssm_parameters(
        self,
        user_pool: cognito.UserPool,
        user_pool_client: cognito.UserPoolClient,
        user_pool_domain: cognito.UserPoolDomain,
        identity_pool: cognito.CfnIdentityPool,
    ) -> None:
        """Create SSM parameters for cross-stack references."""
        resource_prefix = self._props.resource_prefix
        environment = self._props.environment

        # --- API-key HMAC secret -----------------------------------------
        # API keys are stored as HMAC-SHA256(secret, plaintext) rather than a bare
        # digest: the key format is publicly known (``ml_live_``/``ml_test_``
        # prefix), so a bare digest is precomputable if the api-keys table ever
        # leaks. HMAC keeps the hash deterministic — required, because the
        # authorizer resolves a presented key by hash through a GSI — while making
        # it unforgeable without this secret.
        #
        # Generated HERE at deploy time so there is no operator setup step, and
        # only its ARN is published. Consumers are granted read and fetch the value
        # at runtime; the plaintext never enters a Lambda environment variable
        # (nothing else in this platform does that either).
        api_key_hmac_secret = secretsmanager.Secret(
            self,
            "ApiKeyHmacSecret",
            description="HMAC key for API-key hashing (auto-generated; never in an env var)",
            removal_policy=RemovalPolicy.RETAIN,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                # Plain string, not JSON: both consumers use it as raw key material.
                exclude_punctuation=True,
                password_length=64,
            ),
        )
        ssm.StringParameter(
            self,
            "ApiKeyHmacSecretArnParam",
            parameter_name=SSMPaths.api_key_hmac_secret_arn(resource_prefix, environment),
            string_value=api_key_hmac_secret.secret_arn,
            description="ARN of the auto-generated API-key HMAC secret",
        )

        ssm.StringParameter(
            self,
            "UserPoolIdParam",
            parameter_name=SSMPaths.cognito_user_pool_id(resource_prefix, environment),
            string_value=user_pool.user_pool_id,
            description="Cognito User Pool ID",
        )

        ssm.StringParameter(
            self,
            "UserPoolClientIdParam",
            parameter_name=SSMPaths.cognito_user_pool_client_id(resource_prefix, environment),
            string_value=user_pool_client.user_pool_client_id,
            description="Cognito User Pool Client ID",
        )

        ssm.StringParameter(
            self,
            "IdentityPoolIdParam",
            parameter_name=SSMPaths.cognito_identity_pool_id(resource_prefix, environment),
            string_value=identity_pool.ref,
            description="Cognito Identity Pool ID",
        )

        ssm.StringParameter(
            self,
            "CognitoDomainParam",
            parameter_name=SSMPaths.cognito_domain(resource_prefix, environment),
            string_value=f"{user_pool_domain.domain_name}.auth.{self.region}.amazoncognito.com",
            description="Cognito OAuth Domain",
        )

        # Enabled enterprise-federation IdP list for the deployed frontend (Story
        # 1.5). A JSON array of {name, label} — name is the Cognito provider name
        # the Hosted UI routes to (identity_provider=<name>); label is the display
        # text on the sign-in surface. NEVER secrets. The aws-exports.json generator
        # reads this to offer each IdP; an empty array means the sign-in surface
        # shows only the default Cognito button (no regression).
        import json

        federated_idps_public = [
            {"name": idp.idp_id, "label": idp.idp_id} for idp in (self._props.federated_idps or [])
        ]
        ssm.StringParameter(
            self,
            "FederatedIdPsParam",
            parameter_name=SSMPaths.cognito_federated_idps(resource_prefix, environment),
            string_value=json.dumps(federated_idps_public),
            description="Enabled enterprise federation IdPs (name + display label; never secrets)",
        )

    def _create_outputs(
        self,
        user_pool: cognito.UserPool,
        user_pool_client: cognito.UserPoolClient,
        user_pool_domain: cognito.UserPoolDomain,
        identity_pool: cognito.CfnIdentityPool,
    ) -> None:
        """Create CloudFormation outputs for frontend configuration.

        These are plain stack outputs (no ``export_name``) for console
        visibility only. All values are also published to SSM (see
        ``_create_ssm_parameters``), which is what cross-stack consumers and
        the ``aws-exports.json`` generator read. Avoiding a named export keeps
        the previously static, prefix-less names (e.g. ``MediaLakeUserPoolId``)
        from colliding across per-prefix deployments.
        """
        CfnOutput(
            self,
            "UserPoolId",
            value=user_pool.user_pool_id,
            description="Cognito User Pool ID",
        )

        CfnOutput(
            self,
            "UserPoolClientId",
            value=user_pool_client.user_pool_client_id,
            description="Cognito User Pool Client ID",
        )

        CfnOutput(
            self,
            "IdentityPoolId",
            value=identity_pool.ref,
            description="Cognito Identity Pool ID",
        )

        CfnOutput(
            self,
            "CognitoDomain",
            value=f"{user_pool_domain.domain_name}.auth.{self.region}.amazoncognito.com",
            description="Cognito OAuth Domain",
        )

        CfnOutput(
            self,
            "Region",
            value=self.region,
            description="AWS Region",
        )
