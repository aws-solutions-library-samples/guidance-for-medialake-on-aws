"""Tests for the CloudFormation Template Generator worker."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import yaml

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

MEDIA_LAKE_ACCOUNT = "111111111111"
TARGET_ACCOUNT = "222222222222"
TENANT_ID = "t-test123"
TEMPLATE_BUCKET = "ml-dev-cf-templates"


@pytest.fixture(autouse=True)
def _setup_env(monkeypatch):
    """Set required environment variables for all tests."""
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", MEDIA_LAKE_ACCOUNT)
    monkeypatch.setenv("TEMPLATE_BUCKET", TEMPLATE_BUCKET)
    monkeypatch.setenv("PRIMARY_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "cf-template-generator")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")


# ---------------------------------------------------------------------------
# build_cf_template tests
# ---------------------------------------------------------------------------


class TestBuildCfTemplate:
    """Tests for the template building logic."""

    def _build(self, **overrides):
        from config.workers.cf_template_generator.handler import build_cf_template

        defaults = {
            "media_lake_account_id": MEDIA_LAKE_ACCOUNT,
            "external_id": "ml-ext-t-test123-abc123def456",
            "target_account_id": TARGET_ACCOUNT,
            "regions": ["us-east-1", "eu-west-1"],
        }
        defaults.update(overrides)
        return build_cf_template(**defaults)

    def test_template_has_required_resources(self):
        template = self._build()
        resources = template["Resources"]
        assert "MediaLakePermissionsBoundary" in resources
        assert "MediaLakeExecutionRole" in resources
        assert "MediaLakeTrustRole" in resources
        assert "MediaLakeEventDeliveryRole" in resources

    def test_template_has_stack_version_output(self):
        template = self._build()
        outputs = template["Outputs"]
        assert "StackVersion" in outputs
        assert outputs["StackVersion"]["Value"] == "1.1.0"

    def test_template_has_role_arn_outputs(self):
        template = self._build()
        outputs = template["Outputs"]
        assert "TrustRoleArn" in outputs
        assert "ExecutionRoleArn" in outputs
        assert "EventDeliveryRoleArn" in outputs
        assert "PermissionsBoundaryArn" in outputs
        assert "ExternalId" in outputs

    def test_template_has_parameters(self):
        template = self._build()
        params = template["Parameters"]
        assert "ExternalId" in params
        assert params["ExternalId"]["Default"] == "ml-ext-t-test123-abc123def456"
        assert "MediaLakeAccountId" in params
        assert params["MediaLakeAccountId"]["Default"] == MEDIA_LAKE_ACCOUNT

    def test_template_description_includes_regions(self):
        template = self._build(regions=["eu-west-1"])
        assert "eu-west-1" in template["Description"]

    def test_template_description_includes_display_name(self):
        template = self._build(display_name="Partner EU")
        assert "Partner EU" in template["Description"]

    def test_template_is_valid_yaml(self):
        from config.workers.cf_template_generator.handler import render_template_yaml

        template = self._build()
        yaml_str = render_template_yaml(template)
        parsed = yaml.safe_load(yaml_str)
        assert parsed["AWSTemplateFormatVersion"] == "2010-09-09"
        assert "Resources" in parsed


# ---------------------------------------------------------------------------
# Permissions Boundary tests
# ---------------------------------------------------------------------------


class TestPermissionsBoundary:
    """Tests for the MediaLakePermissionsBoundary resource."""

    def _get_boundary(self):
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=MEDIA_LAKE_ACCOUNT,
            external_id="ml-ext-test-abc",
            target_account_id=TARGET_ACCOUNT,
            regions=["us-east-1"],
        )
        return template["Resources"]["MediaLakePermissionsBoundary"]

    def test_type_is_managed_policy(self):
        boundary = self._get_boundary()
        assert boundary["Type"] == "AWS::IAM::ManagedPolicy"

    def test_denies_iam_admin_actions(self):
        boundary = self._get_boundary()
        statements = boundary["Properties"]["PolicyDocument"]["Statement"]
        iam_deny = next(s for s in statements if s["Sid"] == "DenyIAMAdmin")
        assert iam_deny["Effect"] == "Deny"
        assert "iam:CreateUser" in iam_deny["Action"]
        assert "iam:DeleteUser" in iam_deny["Action"]
        assert "iam:AttachRolePolicy" in iam_deny["Action"]
        assert "iam:CreateRole" in iam_deny["Action"]

    def test_denies_organizations(self):
        boundary = self._get_boundary()
        statements = boundary["Properties"]["PolicyDocument"]["Statement"]
        org_deny = next(s for s in statements if s["Sid"] == "DenyOrganizations")
        assert org_deny["Effect"] == "Deny"
        assert org_deny["Action"] == "organizations:*"

    def test_denies_account(self):
        boundary = self._get_boundary()
        statements = boundary["Properties"]["PolicyDocument"]["Statement"]
        acct_deny = next(s for s in statements if s["Sid"] == "DenyAccount")
        assert acct_deny["Effect"] == "Deny"
        assert acct_deny["Action"] == "account:*"

    def test_denies_billing(self):
        boundary = self._get_boundary()
        statements = boundary["Properties"]["PolicyDocument"]["Statement"]
        billing_deny = next(s for s in statements if s["Sid"] == "DenyBilling")
        assert billing_deny["Effect"] == "Deny"
        assert "aws-portal:*" in billing_deny["Action"]
        assert "budgets:*" in billing_deny["Action"]


# ---------------------------------------------------------------------------
# Execution Role tests
# ---------------------------------------------------------------------------


class TestExecutionRole:
    """Tests for the MediaLakeExecutionRole resource."""

    def _get_role(self):
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=MEDIA_LAKE_ACCOUNT,
            external_id="ml-ext-test-abc",
            target_account_id=TARGET_ACCOUNT,
            regions=["us-east-1"],
        )
        return template["Resources"]["MediaLakeExecutionRole"]

    def test_type_is_iam_role(self):
        role = self._get_role()
        assert role["Type"] == "AWS::IAM::Role"

    def test_has_permissions_boundary(self):
        role = self._get_role()
        assert role["Properties"]["PermissionsBoundary"] == {"Ref": "MediaLakePermissionsBoundary"}

    def test_trust_policy_references_media_lake_account(self):
        role = self._get_role()
        trust = role["Properties"]["AssumeRolePolicyDocument"]
        principal = trust["Statement"][0]["Principal"]["AWS"]
        assert MEDIA_LAKE_ACCOUNT in principal

    def test_trust_policy_requires_external_id(self):
        role = self._get_role()
        trust = role["Properties"]["AssumeRolePolicyDocument"]
        condition = trust["Statement"][0]["Condition"]
        assert "StringEquals" in condition
        assert "sts:ExternalId" in condition["StringEquals"]

    def test_allows_s3_read_write(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        s3_stmt = next(s for s in statements if s["Sid"] == "S3ReadWrite")
        assert "s3:GetObject" in s3_stmt["Action"]
        assert "s3:PutObject" in s3_stmt["Action"]

    def test_connectors_only_enablement_is_read_only(self):
        """A connectors-only enablement grants a read-only S3 role
        (no object write); pipelines add the write grant."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=MEDIA_LAKE_ACCOUNT,
            external_id="ml-ext-test-abc",
            target_account_id=TARGET_ACCOUNT,
            regions=["us-east-1"],
            enabled_services=["connectors"],
        )
        role = template["Resources"]["MediaLakeExecutionRole"]
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        s3_stmt = next(s for s in statements if s["Sid"] == "S3ReadWrite")
        assert "s3:GetObject" in s3_stmt["Action"]
        assert "s3:ListBucket" in s3_stmt["Action"]
        assert "s3:PutObject" not in s3_stmt["Action"]
        assert "s3:DeleteObject" not in s3_stmt["Action"]

    def test_allows_sqs(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sqs_stmt = next(s for s in statements if s["Sid"] == "SQS")
        assert "sqs:SendMessage" in sqs_stmt["Action"]

    def test_allows_eventbridge_put_events(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        eb_stmt = next(s for s in statements if s["Sid"] == "EventBridgePutEvents")
        assert eb_stmt["Action"] == "events:PutEvents"

    def test_allows_secrets_manager_get(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sm_stmt = next(s for s in statements if s["Sid"] == "SecretsManager")
        assert sm_stmt["Action"] == "secretsmanager:GetSecretValue"

    def test_allows_step_functions(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sfn_stmt = next(s for s in statements if s["Sid"] == "StepFunctions")
        assert "states:StartExecution" in sfn_stmt["Action"]

    def test_allows_execute_api(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        api_stmt = next(s for s in statements if s["Sid"] == "ExecuteAPI")
        assert api_stmt["Action"] == "execute-api:Invoke"
        assert MEDIA_LAKE_ACCOUNT in api_stmt["Resource"]


# ---------------------------------------------------------------------------
# Trust Role tests
# ---------------------------------------------------------------------------


class TestTrustRole:
    """Tests for the MediaLakeTrustRole resource."""

    def _get_role(self):
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=MEDIA_LAKE_ACCOUNT,
            external_id="ml-ext-test-abc",
            target_account_id=TARGET_ACCOUNT,
            regions=["us-east-1"],
        )
        return template["Resources"]["MediaLakeTrustRole"]

    def test_allows_lambda_management(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        lambda_stmt = next(s for s in statements if s["Sid"] == "LambdaManagement")
        assert "lambda:CreateFunction" in lambda_stmt["Action"]
        assert "lambda:DeleteFunction" in lambda_stmt["Action"]

    def test_allows_reading_the_redrive_function_configuration(self):
        # provision.update_redrive_dlq_url reads the configuration before it
        # writes DLQ_QUEUE_URL; without the read a cross-account satellite's
        # redrive Lambda never learns its DLQ.
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        lambda_stmt = next(s for s in statements if s["Sid"] == "LambdaManagement")
        assert "lambda:GetFunctionConfiguration" in lambda_stmt["Action"]

    def test_every_copy_of_the_stack_version_agrees(self):
        import re
        from pathlib import Path

        from config.domain import version_checker
        from config.workers.cf_template_generator import handler as gen_handler

        assert gen_handler.STACK_VERSION == "1.1.0"
        assert version_checker.CURRENT_TEMPLATE_VERSION == gen_handler.STACK_VERSION
        # The API routes import the API's handler module at import time, so read
        # their constant from source instead of importing them here.
        routes = Path(gen_handler.__file__).resolve().parents[2] / "api" / "routes"
        for name in ("generate_template.py", "update_template.py"):
            match = re.search(r'^STACK_VERSION = "([^"]+)"$', (routes / name).read_text(), re.M)
            assert match and match.group(1) == gen_handler.STACK_VERSION, name

    def test_allows_sqs_management(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sqs_stmt = next(s for s in statements if s["Sid"] == "SQSManagement")
        assert "sqs:CreateQueue" in sqs_stmt["Action"]
        assert "sqs:DeleteQueue" in sqs_stmt["Action"]

    def test_allows_eventbridge_management(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        eb_stmt = next(s for s in statements if s["Sid"] == "EventBridgeManagement")
        assert "events:CreateEventBus" in eb_stmt["Action"]
        assert "events:DeleteEventBus" in eb_stmt["Action"]

    def test_allows_step_functions_management(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sfn_stmt = next(s for s in statements if s["Sid"] == "StepFunctionsManagement")
        assert "states:CreateStateMachine" in sfn_stmt["Action"]

    def test_allows_s3_management(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        s3_stmt = next(s for s in statements if s["Sid"] == "S3Management")
        assert "s3:CreateBucket" in s3_stmt["Action"]
        assert "s3:DeleteBucket" in s3_stmt["Action"]

    def test_resources_scoped_to_ml_prefix(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        lambda_stmt = next(s for s in statements if s["Sid"] == "LambdaManagement")
        # Function and layer resources should be scoped to ml-* or <prefix>-<env>-*
        # event-source-mapping is a wildcard (not name-scoped)
        for resource in lambda_stmt["Resource"]:
            if "event-source-mapping" in resource:
                continue
            assert "ml-" in resource

    def test_has_no_permissions_boundary(self):
        """The trust role carries NO permissions boundary ON PURPOSE: it must
        create/delete the scoped satellite-*/connector-* IAM roles
        (IAMRoleManagement), which the boundary's DenyIAMAdmin would block.
        Safety comes from resource-pattern scoping on the IAM statements."""
        from config.workers.cf_template_generator import handler as gen_handler

        role = self._get_role()
        assert "PermissionsBoundary" not in role["Properties"]
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        iam_stmt = next(s for s in statements if s["Sid"] == "IAMRoleManagement")
        # Exact-set match: ONLY the two name-scoped patterns, nothing broader.
        env_prefix = f"{gen_handler.RESOURCE_PREFIX}-{gen_handler.ENVIRONMENT}"
        assert set(iam_stmt["Resource"]) == {
            f"arn:aws:iam::*:role/{env_prefix}-satellite-*",
            f"arn:aws:iam::*:role/{env_prefix}-connector-*",
        }

    def test_trust_policy_requires_external_id(self):
        role = self._get_role()
        trust = role["Properties"]["AssumeRolePolicyDocument"]
        condition = trust["Statement"][0]["Condition"]
        assert "StringEquals" in condition
        assert "sts:ExternalId" in condition["StringEquals"]


# ---------------------------------------------------------------------------
# Event Delivery Role tests
# ---------------------------------------------------------------------------


class TestEventDeliveryRole:
    """Tests for the MediaLakeEventDeliveryRole resource."""

    def _get_role(self):
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=MEDIA_LAKE_ACCOUNT,
            external_id="ml-ext-test-abc",
            target_account_id=TARGET_ACCOUNT,
            regions=["us-east-1"],
        )
        return template["Resources"]["MediaLakeEventDeliveryRole"]

    def test_only_allows_sqs_send_message(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        assert len(statements) == 1
        assert statements[0]["Action"] == "sqs:SendMessage"

    def test_scoped_to_media_lake_account(self):
        role = self._get_role()
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        assert MEDIA_LAKE_ACCOUNT in statements[0]["Resource"]

    def test_assumed_by_events_service(self):
        role = self._get_role()
        trust = role["Properties"]["AssumeRolePolicyDocument"]
        principal = trust["Statement"][0]["Principal"]["Service"]
        assert principal == "events.amazonaws.com"

    def test_has_permissions_boundary(self):
        role = self._get_role()
        assert role["Properties"]["PermissionsBoundary"] == {"Ref": "MediaLakePermissionsBoundary"}


# ---------------------------------------------------------------------------
# External ID generation tests
# ---------------------------------------------------------------------------


class TestExternalIdGeneration:
    """Tests for External ID generation."""

    def test_external_id_starts_with_prefix(self):
        from config.workers.cf_template_generator.handler import _generate_external_id

        ext_id = _generate_external_id("t-abc123")
        assert ext_id.startswith("ml-ext-t-abc123-")

    def test_external_id_is_unique(self):
        from config.workers.cf_template_generator.handler import _generate_external_id

        ids = {_generate_external_id("t-abc123") for _ in range(100)}
        assert len(ids) == 100


# ---------------------------------------------------------------------------
# Console URL tests
# ---------------------------------------------------------------------------


class TestConsoleUrl:
    """Tests for CloudFormation Console URL generation."""

    def test_console_url_contains_template_url(self):
        from config.workers.cf_template_generator.handler import generate_console_url

        url = generate_console_url("https://s3.amazonaws.com/bucket/template.yaml")
        assert "templateURL" in url
        assert "cloudformation" in url

    def test_console_url_contains_stack_name(self):
        from config.workers.cf_template_generator.handler import generate_console_url

        url = generate_console_url(
            "https://s3.amazonaws.com/bucket/template.yaml",
            stack_name="my-stack",
        )
        assert "stackName=my-stack" in url

    def test_console_url_default_stack_name(self):
        from config.workers.cf_template_generator.handler import generate_console_url

        url = generate_console_url("https://s3.amazonaws.com/bucket/template.yaml")
        assert "ml-dev-MediaLakeTrust" in url


# ---------------------------------------------------------------------------
# Handler integration tests
# ---------------------------------------------------------------------------


class TestHandler:
    """Tests for the full handler flow."""

    def _make_event(self, **overrides):
        defaults = {
            "target_account_id": TARGET_ACCOUNT,
            "regions": ["us-east-1", "eu-west-1"],
            "enabled_services": ["connectors", "pipelines"],
            "display_name": "Test Account",
            "tenant_id": TENANT_ID,
        }
        defaults.update(overrides)
        return defaults

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_returns_success_on_success(self, mock_boto3):
        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        result = handler(self._make_event(), MagicMock())

        assert result["status"] == "success"
        assert result["stack_version"] == "1.1.0"
        assert result["target_account_id"] == TARGET_ACCOUNT
        assert result["tenant_id"] == TENANT_ID
        assert result["external_id"].startswith("ml-ext-")
        assert result["registration_id"].startswith("reg-")
        assert "template" in result
        assert "template_url" in result
        assert "console_url" in result
        assert "expires_at" in result

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_template_is_valid_yaml(self, mock_boto3):
        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        result = handler(self._make_event(), MagicMock())
        parsed = yaml.safe_load(result["template"])
        assert "Resources" in parsed
        assert "MediaLakeTrustRole" in parsed["Resources"]

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_uploads_to_s3(self, mock_boto3):
        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        handler(self._make_event(), MagicMock())

        mock_s3.put_object.assert_called_once()
        call_kwargs = mock_s3.put_object.call_args[1]
        assert call_kwargs["Bucket"] == TEMPLATE_BUCKET
        assert call_kwargs["Key"].startswith("cf-templates/")
        assert call_kwargs["ContentType"] == "application/x-yaml"

    def test_handler_returns_error_when_missing_fields(self):
        from config.workers.cf_template_generator.handler import handler

        result = handler({"target_account_id": "", "regions": [], "tenant_id": ""}, MagicMock())
        assert result["status"] == "error"
        assert "Missing required fields" in result["reason"]

    def test_handler_returns_error_when_account_id_not_set(self, monkeypatch):
        monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", "")
        import importlib

        import config.workers.cf_template_generator.handler as mod

        importlib.reload(mod)

        result = mod.handler(self._make_event(), MagicMock())
        assert result["status"] == "error"
        assert "MEDIA_LAKE_ACCOUNT_ID" in result["reason"]

        # Restore module state for subsequent tests
        monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", MEDIA_LAKE_ACCOUNT)
        importlib.reload(mod)

    def test_handler_succeeds_without_bucket_but_skips_upload(self, monkeypatch):
        """TEMPLATE_BUCKET is optional: without it the handler still returns the
        template (status ``success``) but skips the S3 upload, leaving the
        presigned/console URLs empty. This used to be a hard error; the
        contract changed so template generation degrades instead of failing."""
        monkeypatch.setenv("TEMPLATE_BUCKET", "")
        import importlib

        import config.workers.cf_template_generator.handler as mod

        importlib.reload(mod)

        result = mod.handler(self._make_event(), MagicMock())
        assert result["status"] == "success"
        assert "template" in result
        assert result["template_url"] == ""
        assert result["console_url"] == ""

        # Restore module state for subsequent tests
        monkeypatch.setenv("TEMPLATE_BUCKET", TEMPLATE_BUCKET)
        importlib.reload(mod)

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_returns_regions_in_result(self, mock_boto3):
        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        result = handler(self._make_event(regions=["ap-southeast-1"]), MagicMock())
        assert result["regions"] == ["ap-southeast-1"]

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_console_url_points_to_cloudformation(self, mock_boto3):
        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        result = handler(self._make_event(), MagicMock())
        assert "console.aws.amazon.com/cloudformation" in result["console_url"]

    @patch("config.workers.cf_template_generator.handler.boto3")
    def test_handler_surfaces_principal_and_trust_policy_snippet(self, mock_boto3):
        """The result exposes the Media Lake principal + a copyable trust-policy
        snippet (with the ExternalId condition) alongside the CF template."""
        import json

        from config.workers.cf_template_generator.handler import handler

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.amazonaws.com/presigned"
        mock_boto3.client.return_value = mock_s3

        result = handler(self._make_event(), MagicMock())

        assert result["media_lake_principal"] == f"arn:aws:iam::{MEDIA_LAKE_ACCOUNT}:root"
        trust = json.loads(result["trust_policy"])
        stmt = trust["Statement"][0]
        assert stmt["Action"] == "sts:AssumeRole"
        assert stmt["Principal"]["AWS"] == f"arn:aws:iam::{MEDIA_LAKE_ACCOUNT}:root"
        # the External ID condition binds the trust to this registration
        assert stmt["Condition"]["StringEquals"]["sts:ExternalId"] == result["external_id"]
