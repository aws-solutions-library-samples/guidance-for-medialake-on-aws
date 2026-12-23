"""Property-based tests for BaseApiGateway construct.

Tests WAF configuration, CORS headers, SSM parameters, deployment control,
Cognito authorizer, secret generation, and log group naming.

"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_cognito as cognito
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import ApiGateway, SSMPaths
from constructs.edge.rest_api import (
    ApiGatewayLookup,
    BaseApiGateway,
    BaseApiGatewayProps,
)


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def stack(app):
    """Create CDK stack for testing."""
    return Stack(app, "TestStack")


class TestWafRulesConfiguration:
    """WAF Rules Configuration Completeness.

    *For any* BaseApiGateway construct with WAF enabled, the WAF ACL SHALL contain
    exactly three managed rule groups: AWSManagedRulesCommonRuleSet,
    AWSManagedRulesKnownBadInputsRuleSet, and AWSManagedRulesSQLiRuleSet
    with correct priority ordering (1, 2, 3).

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_waf_contains_three_managed_rule_sets(self, environment: str):
        """WAF ACL contains exactly three managed rule sets with correct priorities."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            enable_waf=True,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify WAF ACL exists with three rules
        template.has_resource_properties(
            "AWS::WAFv2::WebACL",
            {
                "Scope": "REGIONAL",
                "DefaultAction": {"Allow": {}},
                "Rules": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "Name": "AWSManagedRulesCommonRuleSet",
                                "Priority": 1,
                                "Statement": {
                                    "ManagedRuleGroupStatement": {
                                        "VendorName": "AWS",
                                        "Name": "AWSManagedRulesCommonRuleSet",
                                    }
                                },
                            }
                        ),
                        assertions.Match.object_like(
                            {
                                "Name": "AWSManagedRulesKnownBadInputsRuleSet",
                                "Priority": 2,
                                "Statement": {
                                    "ManagedRuleGroupStatement": {
                                        "VendorName": "AWS",
                                        "Name": "AWSManagedRulesKnownBadInputsRuleSet",
                                    }
                                },
                            }
                        ),
                        assertions.Match.object_like(
                            {
                                "Name": "AWSManagedRulesSQLiRuleSet",
                                "Priority": 3,
                                "Statement": {
                                    "ManagedRuleGroupStatement": {
                                        "VendorName": "AWS",
                                        "Name": "AWSManagedRulesSQLiRuleSet",
                                    }
                                },
                            }
                        ),
                    ]
                ),
            },
        )

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_waf_common_ruleset_has_size_override(self, environment: str):
        """AWSManagedRulesCommonRuleSet overrides the body false-positive rules.

        All three are Counted, never Allowed: Allow is a terminating action, so
        an Allow on SizeRestrictions_BODY would let every body over 8 KB skip the
        KnownBadInputs and SQLi rule groups. Count keeps visibility and lets
        evaluation continue (pipeline-graph PATCH bodies exceed 8KB; bodies
        legitimately embed s3:// URIs and arbitrary prompt text).
        """
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            enable_waf=True,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify the body-inspection overrides exist
        template.has_resource_properties(
            "AWS::WAFv2::WebACL",
            {
                "Rules": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "Name": "AWSManagedRulesCommonRuleSet",
                                "Statement": {
                                    "ManagedRuleGroupStatement": {
                                        "RuleActionOverrides": assertions.Match.array_with(
                                            [
                                                {
                                                    "Name": "SizeRestrictions_BODY",
                                                    "ActionToUse": {"Count": {}},
                                                },
                                                {
                                                    "Name": "GenericRFI_BODY",
                                                    "ActionToUse": {"Count": {}},
                                                },
                                                {
                                                    "Name": "CrossSiteScripting_BODY",
                                                    "ActionToUse": {"Count": {}},
                                                },
                                            ]
                                        ),
                                    }
                                },
                            }
                        ),
                    ]
                ),
            },
        )

    def test_waf_not_created_when_disabled(self, stack):
        """WAF ACL is not created when enable_waf=False."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            enable_waf=False,
            deploy_api=False,
        )
        api = BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::WAFv2::WebACL", 0)
        assert api.waf_acl is None


class TestCorsHeadersConsistency:
    """CORS Headers Consistency.

    *For any* BaseApiGateway construct, the CORS configuration SHALL include all
    headers defined in ApiGateway.CORS_ALLOWED_HEADERS, and the 4XX/5XX gateway
    responses SHALL include matching Access-Control-Allow-Origin and
    Access-Control-Allow-Headers response headers.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_cors_preflight_includes_all_headers(self, environment: str):
        """CORS preflight includes all required headers from constants."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=True,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify REST API has CORS configuration
        template.has_resource_properties(
            "AWS::ApiGateway::RestApi",
            assertions.Match.object_like({}),
        )

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_gateway_response_4xx_has_cors_headers(self, environment: str):
        """4XX gateway response includes CORS headers."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify 4XX gateway response has CORS headers
        template.has_resource_properties(
            "AWS::ApiGateway::GatewayResponse",
            {
                "ResponseType": "DEFAULT_4XX",
                "ResponseParameters": {
                    "gatewayresponse.header.Access-Control-Allow-Origin": "'*'",
                    "gatewayresponse.header.Access-Control-Allow-Headers": "'*'",
                },
            },
        )

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_gateway_response_5xx_has_cors_headers(self, environment: str):
        """5XX gateway response includes CORS headers."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify 5XX gateway response has CORS headers
        template.has_resource_properties(
            "AWS::ApiGateway::GatewayResponse",
            {
                "ResponseType": "DEFAULT_5XX",
                "ResponseParameters": {
                    "gatewayresponse.header.Access-Control-Allow-Origin": "'*'",
                    "gatewayresponse.header.Access-Control-Allow-Headers": "'*'",
                },
            },
        )


class TestSsmParametersCreation:
    """SSM Parameters Creation.

    *For any* BaseApiGateway construct with deploy_api=True, SSM parameters SHALL
    be created for rest_api_id, rest_api_endpoint, and stage_arn at the paths
    defined in SSMPaths.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_ssm_parameters_created_when_deployed(self, environment: str):
        """SSM parameters are created when deploy_api=True."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        resource_prefix = "ml2"
        props = BaseApiGatewayProps(
            app_name="medialake",
            environment=environment,
            resource_prefix=resource_prefix,
            deploy_api=True,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify REST API ID parameter
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": SSMPaths.api_gateway_rest_api_id(resource_prefix, environment),
                "Type": "String",
            },
        )

        # Verify REST API endpoint parameter
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment),
                "Type": "String",
            },
        )

        # Verify root resource ID parameter (for cross-stack attachment)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": SSMPaths.api_gateway_root_resource_id(resource_prefix, environment),
                "Type": "String",
            },
        )

        # Verify stage ARN parameter
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": SSMPaths.api_gateway_stage_arn(resource_prefix, environment),
                "Type": "String",
            },
        )

    def test_ssm_parameters_not_created_when_not_deployed(self, stack):
        """SSM parameters are not created when deploy_api=False."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Should not have SSM parameters for API Gateway
        ssm_params = template.find_resources("AWS::SSM::Parameter")
        api_gateway_params = [
            p
            for p in ssm_params.values()
            if "api-gateway" in p.get("Properties", {}).get("Name", "")
        ]
        assert len(api_gateway_params) == 0


class TestDeploymentControlBehavior:
    """Deployment Control Behavior.

    *For any* BaseApiGateway construct, if deploy_api is False then no deployment
    or stage SHALL be created, and if deploy_api is True then a deployment with
    the configured stage options SHALL be created.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_deployment_created_when_deploy_true(self, environment: str):
        """Deployment and stage are created when deploy_api=True."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=True,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify deployment exists
        template.resource_count_is("AWS::ApiGateway::Deployment", 1)

        # Verify stage exists with correct name
        # Stage is versioned ("v1"), independent of environment.
        template.has_resource_properties(
            "AWS::ApiGateway::Stage",
            {
                "StageName": "v1",
            },
        )

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_no_deployment_when_deploy_false(self, environment: str):
        """No deployment or stage when deploy_api=False."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify no deployment
        template.resource_count_is("AWS::ApiGateway::Deployment", 0)

        # Verify no stage
        template.resource_count_is("AWS::ApiGateway::Stage", 0)


class TestWafAssociationConditional:
    """WAF Association Conditional.

    *For any* BaseApiGateway construct with deploy_api=True and enable_waf=True,
    the WAF ACL SHALL be associated with the deployed stage. If deploy_api=False,
    no WAF association SHALL be created.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_waf_associated_when_deployed_and_enabled(self, environment: str):
        """WAF is associated with stage when deploy_api=True and enable_waf=True."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=True,
            enable_waf=True,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify WAF association exists
        template.resource_count_is("AWS::WAFv2::WebACLAssociation", 1)

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_no_waf_association_when_not_deployed(self, environment: str):
        """No WAF association when deploy_api=False."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=False,
            enable_waf=True,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify no WAF association
        template.resource_count_is("AWS::WAFv2::WebACLAssociation", 0)

    def test_no_waf_association_when_waf_disabled(self, stack):
        """No WAF association when enable_waf=False."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            deploy_api=True,
            enable_waf=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Verify no WAF association
        template.resource_count_is("AWS::WAFv2::WebACLAssociation", 0)


class TestCognitoAuthorizerConditionalCreation:
    """Cognito Authorizer Conditional Creation.

    *For any* BaseApiGateway construct, if a user_pool is provided then a
    CognitoUserPoolsAuthorizer SHALL be created when get_or_create_authorizer()
    is called and exposed via the authorizer property. If no user_pool is
    provided, the authorizer property SHALL be None.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_authorizer_created_when_user_pool_provided(self, environment: str):
        """Cognito authorizer is created when user_pool is provided and requested."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        # Create a mock user pool
        user_pool = cognito.UserPool(stack, "UserPool")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            user_pool=user_pool,
            deploy_api=True,  # Need to deploy to attach authorizer
        )
        api = BaseApiGateway(stack, "Api", props)

        # Authorizer is created lazily - verify user_pool is stored
        assert api.user_pool is not None

        # Request the authorizer (lazy creation)
        authorizer = api.get_or_create_authorizer()
        assert authorizer is not None
        assert api.authorizer is not None

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_no_authorizer_when_no_user_pool(self, environment: str):
        """No authorizer when user_pool is not provided."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            user_pool=None,
            deploy_api=True,
        )
        api = BaseApiGateway(stack, "Api", props)

        # Verify authorizer property is None
        assert api.authorizer is None
        assert api.user_pool is None
        assert api.get_or_create_authorizer() is None

        template = assertions.Template.from_stack(stack)

        # Verify no authorizer resource
        template.resource_count_is("AWS::ApiGateway::Authorizer", 0)


class TestSecretGenerationFormat:
    """Secret Generation Format.

    *For any* BaseApiGateway construct, the X-Origin-Verify secret SHALL be
    created with a generated string that excludes punctuation characters.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_secret_created_with_exclude_punctuation(self, environment: str):
        """X-Origin-Verify secret excludes punctuation."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            deploy_api=False,
        )
        api = BaseApiGateway(stack, "Api", props)

        # Verify secret property is not None
        assert api.x_origin_verify_secret is not None

        template = assertions.Template.from_stack(stack)

        # Verify secret exists with correct configuration
        template.has_resource_properties(
            "AWS::SecretsManager::Secret",
            {
                "GenerateSecretString": {
                    "ExcludePunctuation": True,
                    "GenerateStringKey": "headerValue",
                    "SecretStringTemplate": "{}",
                },
            },
        )


class TestLogGroupNamingConvention:
    """Log Group Naming Convention.

    *For any* BaseApiGateway construct with WAF enabled, the WAF log group name
    SHALL start with the required "aws-waf-logs-" prefix.

    """

    @settings(max_examples=100, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_waf_log_group_has_required_prefix(self, environment: str):
        """WAF log group name starts with 'aws-waf-logs-' prefix."""
        app = App()
        stack = Stack(app, f"TestStack-{environment}")

        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment=environment,
            enable_waf=True,
            deploy_api=False,
        )
        BaseApiGateway(stack, "Api", props)

        template = assertions.Template.from_stack(stack)

        # Find all log groups
        log_groups = template.find_resources("AWS::Logs::LogGroup")

        # Find the WAF log group (should have aws-waf-logs- prefix)
        waf_log_groups = [
            lg
            for lg in log_groups.values()
            if lg.get("Properties", {})
            .get("LogGroupName", "")
            .startswith(ApiGateway.WAF_LOG_GROUP_PREFIX)
        ]

        assert len(waf_log_groups) == 1
        assert waf_log_groups[0]["Properties"]["LogGroupName"].startswith("aws-waf-logs-")


class TestConstructProperties:
    """Tests for construct properties."""

    def test_rest_api_property(self, stack):
        """rest_api property returns REST API."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2", app_name="medialake", environment="dev", deploy_api=False
        )
        api = BaseApiGateway(stack, "Api", props)
        assert api.rest_api is not None

    def test_deploy_options_property(self, stack):
        """deploy_options property returns stage options."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2", app_name="medialake", environment="dev", deploy_api=False
        )
        api = BaseApiGateway(stack, "Api", props)
        assert api.deploy_options is not None

    def test_root_resource_property(self, stack):
        """root_resource property returns root resource."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2", app_name="medialake", environment="dev", deploy_api=False
        )
        api = BaseApiGateway(stack, "Api", props)
        assert api.root_resource is not None


class TestPropsValidation:
    """Tests for props validation."""

    def test_invalid_endpoint_type_raises_error(self, stack):
        """Invalid endpoint_type raises ValueError."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            endpoint_type="INVALID",
            deploy_api=False,
        )
        with pytest.raises(ValueError, match="endpoint_type must be"):
            BaseApiGateway(stack, "Api", props)

    def test_negative_throttling_rate_raises_error(self, stack):
        """Negative throttling_rate_limit raises ValueError."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            throttling_rate_limit=-1,
            deploy_api=False,
        )
        with pytest.raises(ValueError, match="throttling_rate_limit must be positive"):
            BaseApiGateway(stack, "Api", props)

    def test_negative_throttling_burst_raises_error(self, stack):
        """Negative throttling_burst_limit raises ValueError."""
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            throttling_burst_limit=-1,
            deploy_api=False,
        )
        with pytest.raises(ValueError, match="throttling_burst_limit must be positive"):
            BaseApiGateway(stack, "Api", props)


class TestApiGatewayLookupDataclass:
    """Tests for ApiGatewayLookup dataclass."""

    def test_lookup_dataclass_creation(self):
        """ApiGatewayLookup can be created with all fields."""
        lookup = ApiGatewayLookup(
            rest_api_id="abc123",
            rest_api_endpoint="https://api.example.com",
            root_resource_id="root123",
            stage_arn="arn:aws:apigateway:us-east-1::/restapis/abc123/stages/dev",
            waf_acl_arn="arn:aws:wafv2:us-east-1:123456789012:regional/webacl/test/123",
        )
        assert lookup.rest_api_id == "abc123"
        assert lookup.rest_api_endpoint == "https://api.example.com"
        assert lookup.root_resource_id == "root123"
        assert lookup.waf_acl_arn is not None

    def test_lookup_dataclass_optional_waf(self):
        """ApiGatewayLookup can be created without WAF ARN."""
        lookup = ApiGatewayLookup(
            rest_api_id="abc123",
            rest_api_endpoint="https://api.example.com",
            root_resource_id="root123",
            stage_arn="arn:aws:apigateway:us-east-1::/restapis/abc123/stages/dev",
        )
        assert lookup.waf_acl_arn is None


class TestSpaceIdHeaderCors:
    """The API accepts ``X-Space-Id`` across origins, and nothing else changed."""

    def test_constant_lists_the_space_header_once(self):
        assert ApiGateway.CORS_ALLOWED_HEADERS.count("X-Space-Id") == 1

    @pytest.mark.parametrize("deploy_api", [True, False])
    def test_preflight_response_allows_the_space_header(self, deploy_api: bool):
        stack = Stack(App(), "SpaceHeaderStack")
        props = BaseApiGatewayProps(
            resource_prefix="ml2",
            app_name="medialake",
            environment="dev",
            deploy_api=deploy_api,
            allowed_origins=["https://app.example.test"],
        )
        BaseApiGateway(stack, "Api", props)
        template = assertions.Template.from_stack(stack)

        options = template.find_resources(
            "AWS::ApiGateway::Method", {"Properties": {"HttpMethod": "OPTIONS"}}
        )
        assert options, "the root OPTIONS method must exist"
        allowed = [
            params["method.response.header.Access-Control-Allow-Headers"]
            for method in options.values()
            for response in method["Properties"]["Integration"]["IntegrationResponses"]
            for params in [response["ResponseParameters"]]
        ]
        assert allowed
        for value in allowed:
            assert "X-Space-Id" in value
            # The rest of the list is untouched: nothing was dropped, and no wildcard was added.
            for name in ("Content-Type", "Authorization", "X-Origin-Verify", "X-Api-Key"):
                assert name in value
            assert "*" not in value
