"""Property-based tests for CloudFormation Template Generator.

**CloudFormation Template Validity**

For any valid GenerateTemplateRequest (12-digit account ID, at least one valid
region), the generated CloudFormation YAML SHALL contain resources for
MediaLakeTrustRole, MediaLakeExecutionRole, MediaLakePermissionsBoundary, and
MediaLakeEventDeliveryRole. The PermissionsBoundary SHALL contain deny
statements for IAM administration, Organizations, Account, and Billing actions.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)


@pytest.fixture(autouse=True)
def _setup_env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", "111111111111")
    monkeypatch.setenv("TEMPLATE_BUCKET", "ml-dev-cf-templates")
    monkeypatch.setenv("PRIMARY_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "cf-template-generator")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

AWS_REGIONS = [
    "us-east-1",
    "us-east-2",
    "us-west-1",
    "us-west-2",
    "eu-west-1",
    "eu-west-2",
    "eu-west-3",
    "eu-central-1",
    "eu-north-1",
    "ap-southeast-1",
    "ap-southeast-2",
    "ap-northeast-1",
    "ap-northeast-2",
    "ap-south-1",
    "sa-east-1",
    "ca-central-1",
    "me-south-1",
    "af-south-1",
]

account_id_strategy = st.from_regex(r"\d{12}", fullmatch=True)
region_strategy = st.sampled_from(AWS_REGIONS)
regions_strategy = st.lists(region_strategy, min_size=1, max_size=5, unique=True)
external_id_strategy = st.from_regex(r"ml-ext-t-[a-z0-9]{6}-[a-f0-9]{12}", fullmatch=True)
display_name_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Z")),
    min_size=0,
    max_size=100,
)

REQUIRED_RESOURCES = [
    "MediaLakePermissionsBoundary",
    "MediaLakeExecutionRole",
    "MediaLakeTrustRole",
    "MediaLakeEventDeliveryRole",
]

REQUIRED_BOUNDARY_DENY_SIDS = [
    "DenyIAMAdmin",
    "DenyOrganizations",
    "DenyAccount",
    "DenyBilling",
]

# ---------------------------------------------------------------------------
# CloudFormation Template Validity
# ---------------------------------------------------------------------------


class TestProperty12CloudFormationTemplateValidity:
    """CloudFormation Template Validity.

    For any valid GenerateTemplateRequest (12-digit account ID, at least one
    valid region), the generated CloudFormation YAML SHALL contain resources
    for MediaLakeTrustRole, MediaLakeExecutionRole,
    MediaLakePermissionsBoundary, and MediaLakeEventDeliveryRole. The
    PermissionsBoundary SHALL contain deny statements for IAM administration,
    Organizations, Account, and Billing actions.

    """

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
        display_name=display_name_strategy,
    )
    def test_template_contains_all_required_resources(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
        display_name,
    ):
        """Req 21.4: Template creates all four IAM resources."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
            display_name=display_name,
        )

        assert "Resources" in template
        for resource_name in REQUIRED_RESOURCES:
            assert resource_name in template["Resources"], (
                f"Missing required resource: {resource_name}"
            )

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_template_is_valid_yaml(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 21.1: Generated template is valid YAML with CF format version."""
        from config.workers.cf_template_generator.handler import (
            build_cf_template,
            render_template_yaml,
        )

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )
        yaml_str = render_template_yaml(template)
        parsed = yaml.safe_load(yaml_str)

        assert parsed["AWSTemplateFormatVersion"] == "2010-09-09"
        assert "Resources" in parsed
        assert "Outputs" in parsed

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_permissions_boundary_has_all_deny_statements(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 24.1: PermissionsBoundary denies IAM admin, Orgs, Account, Billing."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )

        boundary = template["Resources"]["MediaLakePermissionsBoundary"]
        statements = boundary["Properties"]["PolicyDocument"]["Statement"]
        sids = {s["Sid"] for s in statements}

        for required_sid in REQUIRED_BOUNDARY_DENY_SIDS:
            assert required_sid in sids, f"Missing deny statement: {required_sid}"

        # A permissions boundary defines a CEILING, so it needs exactly one
        # broad Allow to set that ceiling; every other statement must be a
        # Deny (IAM admin / Orgs / Account / Billing).
        allows = [s for s in statements if s["Effect"] == "Allow"]
        assert len(allows) == 1
        assert allows[0]["Sid"] == "AllowAll"
        for stmt in statements:
            if stmt["Sid"] == "AllowAll":
                continue
            assert stmt["Effect"] == "Deny"

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_execution_role_has_required_permissions(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 24.2: ExecutionRole allows S3, SQS, EB, CW, X-Ray, SM, SFN, API."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )

        role = template["Resources"]["MediaLakeExecutionRole"]
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sids = {s["Sid"] for s in statements}

        required_sids = {
            "S3ReadWrite",
            "SQS",
            "EventBridgePutEvents",
            "CloudWatch",
            "XRay",
            "SecretsManager",
            "StepFunctions",
            "ExecuteAPI",
        }
        assert required_sids.issubset(sids), f"Missing: {required_sids - sids}"

        # Verify permissions boundary is attached
        assert role["Properties"]["PermissionsBoundary"] == {"Ref": "MediaLakePermissionsBoundary"}

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_trust_role_scoped_to_ml_prefix(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 24.3: TrustRole resources scoped to ml-* and env-prefix-*."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )

        role = template["Resources"]["MediaLakeTrustRole"]
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        sids = {s["Sid"] for s in statements}

        required_sids = {
            "LambdaManagement",
            "SQSManagement",
            "EventBridgeManagement",
            "StepFunctionsManagement",
            "S3Management",
            "CloudWatchManagement",
        }
        assert required_sids.issubset(sids), f"Missing: {required_sids - sids}"

        # The trust role carries NO permissions boundary ON PURPOSE: it must
        # create/delete the scoped satellite-*/connector-* IAM roles
        # (IAMRoleManagement), which the boundary's DenyIAMAdmin would block.
        # Its safety comes from resource-pattern scoping instead — the IAM
        # statement must contain EXACTLY the two name-scoped role patterns,
        # nothing broader.
        assert "PermissionsBoundary" not in role["Properties"]
        from config.workers.cf_template_generator import handler as gen_handler

        iam_stmt = next(s for s in statements if s["Sid"] == "IAMRoleManagement")
        env_prefix = f"{gen_handler.RESOURCE_PREFIX}-{gen_handler.ENVIRONMENT}"
        assert set(iam_stmt["Resource"]) == {
            f"arn:aws:iam::*:role/{env_prefix}-satellite-*",
            f"arn:aws:iam::*:role/{env_prefix}-connector-*",
        }

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_event_delivery_role_only_sqs_send(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 24.4: EventDeliveryRole only allows sqs:SendMessage to ML account."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )

        role = template["Resources"]["MediaLakeEventDeliveryRole"]
        statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]

        assert len(statements) == 1
        assert statements[0]["Action"] == "sqs:SendMessage"
        assert media_lake_account in statements[0]["Resource"]

        # Verify permissions boundary is attached
        assert role["Properties"]["PermissionsBoundary"] == {"Ref": "MediaLakePermissionsBoundary"}

    @settings(max_examples=50, deadline=5000)
    @given(
        media_lake_account=account_id_strategy,
        external_id=external_id_strategy,
        target_account=account_id_strategy,
        regions=regions_strategy,
    )
    def test_stack_version_output_present(
        self,
        media_lake_account,
        external_id,
        target_account,
        regions,
    ):
        """Req 21.4: Template includes StackVersion output."""
        from config.workers.cf_template_generator.handler import build_cf_template

        template = build_cf_template(
            media_lake_account_id=media_lake_account,
            external_id=external_id,
            target_account_id=target_account,
            regions=regions,
        )

        assert "StackVersion" in template["Outputs"]
        assert template["Outputs"]["StackVersion"]["Value"] is not None
