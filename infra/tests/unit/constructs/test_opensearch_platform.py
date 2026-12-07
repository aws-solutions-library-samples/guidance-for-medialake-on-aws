"""CDK tests for OpenSearchPlatform construct.

Tests that the OpenSearchPlatform correctly:
- Creates an OpenSearch domain with engine version 3.3
- Enables all log publishing options (audit, app, slow search, slow index)
- Creates IAM roles for registered categories
- Creates CloudWatch log groups for each log type
- Creates a custom resource for provisioning (finalize)
- Publishes SSM parameters for endpoint, domain ARN, and category roles
"""

import json
import os
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Match, Template

from constants import OpenSearch as OsConst
from constants import ResourceNames
from constructs.data.search_platform import (
    OpenSearchCategory,
    OpenSearchPlatform,
    OpenSearchPlatformProps,
)

# Static, test-only naming inputs (decoupled from the real deploy config); the
# expected domain name derives from the same prefix + production helper.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"

# Keep a reference to the real from_asset so the patch can delegate
_real_from_asset = lambda_.Code.from_asset


def _patched_from_asset(path, **kwargs):
    """Return inline code when the asset path doesn't exist on disk."""
    if os.path.exists(path):
        return _real_from_asset(path, **kwargs)
    return lambda_.Code.from_inline("# stub for testing")


def _body_of(entry: dict) -> dict:
    """The index body from a provisioner payload entry.

    Bodies travel as `body_json` (a JSON string) because CloudFormation coerces
    every scalar in ResourceProperties to a string, which breaks the strictly
    Integer-typed parameters of a `knn_vector` mapping. Tests must parse it for
    the same reason the provisioner does. See
    tests/unit/constructs/test_provisioner_payload_types.py.
    """
    if "body_json" in entry:
        return json.loads(entry["body_json"])
    return entry["body"]


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _build_search_platform(app: App, env: Environment, *, finalize: bool = False) -> Template:
    """Build an OpenSearchPlatform inside a minimal Stack."""
    stack = Stack(app, "TestStack", env=env)

    vpc = ec2.Vpc(stack, "Vpc")
    os_sg = ec2.SecurityGroup(stack, "OsSg", vpc=vpc)
    lambda_sg = ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc)
    key = kms.Key(stack, "Key")

    sp = OpenSearchPlatform(
        stack,
        "SP",
        props=OpenSearchPlatformProps(
            vpc=vpc,
            opensearch_sg=os_sg,
            lambda_sg=lambda_sg,
            kms_key=key,
            environment=TEST_ENVIRONMENT,
            resource_prefix=TEST_RESOURCE_PREFIX,
            removal_policy=RemovalPolicy.DESTROY,
        ),
    )
    sp.register_category(
        OpenSearchCategory(name="test-cat", index_patterns=["test-*"], allowed_actions=["read"])
    )
    if finalize:
        sp.finalize()
    return Template.from_stack(stack)


# ---------------------------------------------------------------------------
# Domain-level tests (no finalize needed)
# ---------------------------------------------------------------------------


class TestOpenSearchPlatformDomain:
    def test_domain_uses_opensearch_3_3(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {"EngineVersion": "OpenSearch_3.3"},
        )

    def test_domain_has_all_log_publishing_options(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {
                "LogPublishingOptions": {
                    "ES_APPLICATION_LOGS": Match.object_like({"Enabled": True}),
                    "SEARCH_SLOW_LOGS": Match.object_like({"Enabled": True}),
                    "INDEX_SLOW_LOGS": Match.object_like({"Enabled": True}),
                    "AUDIT_LOGS": Match.object_like({"Enabled": True}),
                }
            },
        )

    def test_domain_creates_log_groups(self, app, env):
        template = _build_search_platform(app, env)
        # 4 log groups: slow search, slow index, app, audit
        template.resource_count_is("AWS::Logs::LogGroup", 4)

    def test_domain_enforces_https(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {"DomainEndpointOptions": Match.object_like({"EnforceHTTPS": True})},
        )

    def test_domain_encryption_at_rest(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {"EncryptionAtRestOptions": Match.object_like({"Enabled": True})},
        )

    def test_domain_node_to_node_encryption(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {"NodeToNodeEncryptionOptions": Match.object_like({"Enabled": True})},
        )

    def test_domain_has_explicit_name(self, app, env):
        template = _build_search_platform(app, env)
        expected_domain_name = ResourceNames.opensearch_domain_name(
            OsConst.DOMAIN_NAME, TEST_ENVIRONMENT, TEST_RESOURCE_PREFIX
        )
        template.has_resource_properties(
            "AWS::OpenSearchService::Domain",
            {"DomainName": expected_domain_name},
        )


# ---------------------------------------------------------------------------
# IAM tests (no finalize needed)
# ---------------------------------------------------------------------------


class TestOpenSearchPlatformIam:
    def test_master_role_created(self, app, env):
        template = _build_search_platform(app, env)
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "AssumeRolePolicyDocument": Match.object_like(
                    {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Principal": {"Service": "lambda.amazonaws.com"},
                                    }
                                )
                            ]
                        )
                    }
                )
            },
        )

    def test_register_category_creates_iam_role(self, app, env):
        template = _build_search_platform(app, env)
        # Category role + master role both have lambda.amazonaws.com principal
        roles = template.find_resources("AWS::IAM::Role")
        assert len(roles) >= 2, "Expected at least master role + category role"


# ---------------------------------------------------------------------------
# Finalize tests — monkeypatch Code.from_asset for missing paths
# ---------------------------------------------------------------------------


class TestOpenSearchPlatformFinalize:
    """Tests that require finalize() — provisioner Lambda, custom resource, SSM params.

    Code.from_asset() is patched to return inline code for paths that don't
    exist on disk (the provisioner entry is relative to the repo root).
    """

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_finalize_creates_custom_resource(self, _mock, app, env):
        template = _build_search_platform(app, env, finalize=True)
        template.resource_count_is("AWS::CloudFormation::CustomResource", 1)

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_opensearch_ssm_endpoint_param_exists(self, _mock, app, env):
        template = _build_search_platform(app, env, finalize=True)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("opensearch/endpoint")},
        )

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_opensearch_ssm_domain_arn_param_exists(self, _mock, app, env):
        template = _build_search_platform(app, env, finalize=True)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("opensearch/domain-arn")},
        )

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_opensearch_ssm_category_role_param_exists(self, _mock, app, env):
        template = _build_search_platform(app, env, finalize=True)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("opensearch/roles/test-cat-role-arn")},
        )


# ---------------------------------------------------------------------------
# The legacy schema-model indexes are not bootstrapped
# ---------------------------------------------------------------------------


class TestLegacySchemaIndexesAreGone:
    """``schema-0001`` (the V1 discovery index), ``assets-0001`` and ``entities-0001`` were
    provisioned here and nothing reads or writes them since the legacy schema model went.
    Re-adding one would bring back an unread, dynamic-ish index on every fresh cluster."""

    @staticmethod
    def _provisioner_payload(template: Template) -> dict:
        crs = template.find_resources("AWS::CloudFormation::CustomResource")
        for res in crs.values():
            props = res["Properties"]
            if "indices" in props:
                return props
        raise AssertionError("No provisioner custom resource with an 'indices' payload found")

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_no_legacy_index_or_template_is_provisioned(self, _mock, app, env):
        payload = self._provisioner_payload(_build_search_platform(app, env, finalize=True))
        index_names = {i.get("name") for i in payload["indices"]}
        template_names = {t.get("name") for t in payload["templates"]}
        assert not index_names & {"schema-0001", "assets-0001", "entities-0001"}
        assert not template_names & {"schema-template", "assets-template"}
        for gone in ("INDEX_SCHEMA", "INDEX_ASSETS", "INDEX_ENTITIES", "CATEGORY_SCHEMA"):
            assert not hasattr(OsConst, gone), gone


# ---------------------------------------------------------------------------
# Playback state + event stream provisioning
# ---------------------------------------------------------------------------


class TestPlaybackCategoryProvisioning:
    """Pins the category-owned ISM/rollover splice and the Playback targets.

    A category can now declare ``ism_policies`` and ``rollover_indices`` next
    to its templates/indices, and the pipelines category uses this to ship the
    Playback state alias pair + event rollover stream. If the splice ever
    drops one of these, the dispatcher's first write dynamic-maps or 404s.
    """

    def _build_with_playback_category(self, app: App, env: Environment) -> Template:
        stack = Stack(app, "TestStack", env=env)
        vpc = ec2.Vpc(stack, "Vpc")
        os_sg = ec2.SecurityGroup(stack, "OsSg", vpc=vpc)
        lambda_sg = ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc)
        key = kms.Key(stack, "Key")
        sp = OpenSearchPlatform(
            stack,
            "SP",
            props=OpenSearchPlatformProps(
                vpc=vpc,
                opensearch_sg=os_sg,
                lambda_sg=lambda_sg,
                kms_key=key,
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        # Mirror the DataPlaneStack pipelines-category registration shape.
        sp.register_category(
            OpenSearchCategory(
                name="pipelines",
                index_patterns=[
                    OsConst.PLAYBACK_STATE_PATTERN,
                    OsConst.PLAYBACK_EVENTS_PATTERN,
                ],
                allowed_actions=["write", "read"],
                index_templates=[
                    {
                        "name": OsConst.PLAYBACK_STATE_TEMPLATE,
                        "body": OsConst.PLAYBACK_STATE_TEMPLATE_BODY,
                    },
                    {
                        "name": OsConst.PLAYBACK_EVENTS_TEMPLATE,
                        "body": OsConst.PLAYBACK_EVENTS_TEMPLATE_BODY,
                    },
                ],
                ism_policies=[
                    {
                        "id": OsConst.PLAYBACK_EVENTS_ISM_POLICY,
                        "body": OsConst.PLAYBACK_EVENTS_ISM_POLICY_BODY,
                    }
                ],
                rollover_indices=[
                    {
                        "name": OsConst.PLAYBACK_STATE_INDEX,
                        "alias_write": OsConst.PLAYBACK_STATE_WRITE_ALIAS,
                        "alias_read": OsConst.PLAYBACK_STATE_READ_ALIAS,
                    },
                    {
                        "name": OsConst.PLAYBACK_EVENTS_INITIAL_INDEX,
                        "alias_write": OsConst.PLAYBACK_EVENTS_WRITE_ALIAS,
                        "alias_read": OsConst.PLAYBACK_EVENTS_READ_ALIAS,
                    },
                ],
            )
        )
        sp.finalize()
        return Template.from_stack(stack)

    def _payload(self, template: Template) -> dict:
        crs = template.find_resources("AWS::CloudFormation::CustomResource")
        for res in crs.values():
            props = res["Properties"]
            if "indices" in props:
                return props
        raise AssertionError("No provisioner custom resource found")

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_category_ism_policies_reach_the_provisioner(self, _mock, app, env):
        payload = self._payload(self._build_with_playback_category(app, env))
        policy_ids = [p["id"] for p in payload["ism_policies"]]
        assert OsConst.PLAYBACK_EVENTS_ISM_POLICY in policy_ids

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_category_rollover_indices_reach_the_provisioner(self, _mock, app, env):
        payload = self._payload(self._build_with_playback_category(app, env))
        rollovers = {r["name"]: r for r in payload["rollover_indices"]}
        state = rollovers[OsConst.PLAYBACK_STATE_INDEX]
        assert state["alias_write"] == OsConst.PLAYBACK_STATE_WRITE_ALIAS
        assert state["alias_read"] == OsConst.PLAYBACK_STATE_READ_ALIAS
        events = rollovers[OsConst.PLAYBACK_EVENTS_INITIAL_INDEX]
        assert events["alias_write"] == OsConst.PLAYBACK_EVENTS_WRITE_ALIAS
        assert events["alias_read"] == OsConst.PLAYBACK_EVENTS_READ_ALIAS

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_playback_templates_are_strict_mapped(self, _mock, app, env):
        payload = self._payload(self._build_with_playback_category(app, env))
        templates = {t["name"]: _body_of(t) for t in payload["templates"]}
        state_mappings = templates[OsConst.PLAYBACK_STATE_TEMPLATE]["template"]["mappings"]
        events_mappings = templates[OsConst.PLAYBACK_EVENTS_TEMPLATE]["template"]["mappings"]
        # dynamic: strict — an unknown field must be a write failure, never a
        # silent dynamic mapping.
        assert state_mappings["dynamic"] == "strict"
        assert events_mappings["dynamic"] == "strict"
        # The reconciler-owned playback object is in the mapping from day one.
        assert "playback" in state_mappings["properties"]
        # The events template carries the ISM rollover alias binding.
        events_settings = templates[OsConst.PLAYBACK_EVENTS_TEMPLATE]["template"]["settings"]
        assert (
            events_settings["index.plugins.index_state_management.rollover_alias"]
            == OsConst.PLAYBACK_EVENTS_WRITE_ALIAS
        )

    def test_events_ism_policy_matches_spec_defaults(self):
        """Rollover 30GiB/7d; hot 30d; warm +60d (delete at 90d)."""
        policy = OsConst.PLAYBACK_EVENTS_ISM_POLICY_BODY["policy"]
        states = {s["name"]: s for s in policy["states"]}
        rollover = states["hot"]["actions"][0]["rollover"]
        assert rollover["min_primary_shard_size"] == "30gb"
        assert rollover["min_index_age"] == "7d"
        assert states["hot"]["transitions"][0]["conditions"]["min_index_age"] == "30d"
        assert states["warm"]["transitions"][0]["conditions"]["min_index_age"] == "90d"
        assert states["delete"]["actions"] == [{"delete": {}}]


# Entity read-plane provisioning
# ---------------------------------------------------------------------------


class TestContentIndexWriterProvisioning:
    """Pins the payload plumbing: a writer category's per-tenant content-index patterns
    ride the provisioner payload with read and write only, beside its other patterns.

    (The full DataPlaneStack cannot synth in the test harness — its stack tests
    are quarantined — so the category is registered here construct-level with
    the SAME constants the stack uses.)
    """

    def _build_with_entities_category(self, app: App, env: Environment) -> Template:
        from constants import ContentIndex as ContentIndexConst

        stack = Stack(app, "TestStack", env=env)
        vpc = ec2.Vpc(stack, "Vpc")
        os_sg = ec2.SecurityGroup(stack, "OsSg", vpc=vpc)
        lambda_sg = ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc)
        key = kms.Key(stack, "Key")
        sp = OpenSearchPlatform(
            stack,
            "SP",
            props=OpenSearchPlatformProps(
                vpc=vpc,
                opensearch_sg=os_sg,
                lambda_sg=lambda_sg,
                kms_key=key,
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        sp.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_ENTITIES,
                index_patterns=["entities-*"],
                allowed_actions=["create_index", "write", "read"],
                content_index_patterns=ContentIndexConst.family_patterns(
                    ContentIndexConst.FAMILY_ENTITIES
                ),
            )
        )
        sp.finalize()
        return Template.from_stack(stack)

    def _provisioner_payload(self, template: Template) -> dict:
        crs = template.find_resources("AWS::CloudFormation::CustomResource")
        for res in crs.values():
            props = res["Properties"]
            if "categories" in props:
                return props
        raise AssertionError("No provisioner custom resource with a 'categories' payload found")

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_content_index_patterns_ride_the_payload_read_and_write_only(self, _mock, app, env):
        payload = self._provisioner_payload(self._build_with_entities_category(app, env))
        entities = next(c for c in payload["categories"] if c["name"] == OsConst.CATEGORY_ENTITIES)
        assert entities["content_index_patterns"] == ["entities_*"]
        assert entities["content_index_actions"] == ["read", "write"]
        # The category's own patterns are unchanged; the content-index entry never widens them.
        assert entities["index_patterns"] == ["entities-*"]

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_no_shared_read_plane_index_is_provisioned(self, _mock, app, env):
        """Relationship documents live in each tenant's entities index now."""
        payload = self._provisioner_payload(self._build_with_entities_category(app, env))
        names = {i["name"] for i in payload["indices"]} | {t["name"] for t in payload["templates"]}
        assert not any("relationships" in n or "asset-links" in n for n in names), names

    @patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset)
    def test_categories_without_read_only_patterns_carry_empty_list(self, _mock, app, env):
        """The payload key is always present (provisioner reads it with .get)."""
        payload = self._provisioner_payload(_build_search_platform(app, env, finalize=True))
        test_cat = next(c for c in payload["categories"] if c["name"] == "test-cat")
        assert test_cat["read_only_index_patterns"] == []
