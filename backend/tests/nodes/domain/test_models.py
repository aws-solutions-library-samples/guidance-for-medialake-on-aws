"""Unit tests for domain models — concrete examples, no hypothesis.

Tests all enum values, Pydantic model validation (valid/invalid),
and from_dynamo_item() whitelist extraction for NodeDefinition and NodeVersion.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.models import (
    CreateNodeRequest,
    ExecutionPattern,
    FieldType,
    LambdaProfile,
    NodeCategory,
    NodeDefinition,
    NodeExecutionStatus,
    NodeVersion,
    NodeVersionDefinition,
)

# ---------------------------------------------------------------------------
# 1. Enum value tests
# ---------------------------------------------------------------------------


class TestNodeCategoryEnum:
    """NodeCategory has exactly 10 members."""

    def test_member_count(self):
        assert len(NodeCategory) == 11

    @pytest.mark.parametrize(
        "value",
        [
            "trigger",
            "media_processing",
            "content_analysis",
            "content_generation",
            "data_transformation",
            "review",
            "entities",
            "asset_operations",
            "collections",
            "flow",
        ],
    )
    def test_valid_values(self, value: str):
        assert NodeCategory(value) == value


class TestExecutionPatternEnum:
    """ExecutionPattern has exactly 6 members.

    Must stay in sync with ``pipelines.domain.models.ExecutionPattern``; the
    missing ``human_approval`` member silently un-registered the human-review
    node, because the catalog seeder validates manifests against this enum.
    """

    def test_member_count(self):
        assert len(ExecutionPattern) == 7

    @pytest.mark.parametrize(
        "value",
        [
            "lambda",
            "ecs_fargate",
            "aws_batch",
            "agentcore",
            "human_approval",
            "task_token",
            "eventbridge",
        ],
    )
    def test_valid_values(self, value: str):
        assert ExecutionPattern(value) == value


class TestLambdaProfileEnum:
    """The profiles a node may declare.

    Asserted as an exact SET rather than a count: a count tells you the number
    moved, a set tells you which rung appeared or vanished. Adding a rung is a
    three-place change — this enum, ``_PROFILE_SIZING`` in the pipelines deploy
    worker, and ``LambdaProfiles`` in the CDK construct — and those have drifted
    twice already, so the parity between them is pinned separately by
    ``backend/tests/pipelines/test_node_profile_sizing.py``.
    """

    #: API / API_PARALLEL are deprecated FOR NODES (their 35 s timeout is API
    #: Gateway's limit, which no Step Functions node is subject to) but remain
    #: legal so a third-party node declaring one still resolves.
    EXPECTED = {
        "API",
        "API_PARALLEL",
        "BACKGROUND",
        "HEAVY",
        "LIGHT",
        "VCPU_1",
        "VCPU_2",
        "VCPU_4",
        "VCPU_6",
    }

    def test_members_are_exactly_the_expected_set(self):
        assert {profile.value for profile in LambdaProfile} == self.EXPECTED

    @pytest.mark.parametrize(
        "value",
        sorted(EXPECTED),
    )
    def test_valid_values(self, value: str):
        assert LambdaProfile(value) == value


class TestFieldTypeEnum:
    """FieldType has 18 members (16 core + integration_reference + prompt_slots)."""

    def test_member_count(self):
        assert len(FieldType) == 18

    @pytest.mark.parametrize(
        "value",
        [
            "text",
            "textarea",
            "number",
            "select",
            "multiselect",
            "checkbox",
            "slider",
            "color",
            "file",
            "json",
            "code",
            "variable",
            "group",
            "conditional",
            "keyvalue",
        ],
    )
    def test_valid_values(self, value: str):
        assert FieldType(value) == value


class TestNodeExecutionStatusEnum:
    """NodeExecutionStatus has exactly 5 members."""

    def test_member_count(self):
        assert len(NodeExecutionStatus) == 5

    @pytest.mark.parametrize(
        "value",
        ["pending", "running", "completed", "failed", "cancelled"],
    )
    def test_valid_values(self, value: str):
        assert NodeExecutionStatus(value) == value


# ---------------------------------------------------------------------------
# 2. NodeVersionDefinition construction
# ---------------------------------------------------------------------------

_VALID_NVD_KWARGS = {
    "node_id": "send-email",
    "version": "1.0.0",
    "runtime": "python3.13",
    "category": "media_processing",
    "title": "Send Email",
    "execution_pattern": "lambda",
}


class TestNodeVersionDefinition:
    """Valid and invalid NodeVersionDefinition construction."""

    def test_valid_minimal(self):
        nvd = NodeVersionDefinition(**_VALID_NVD_KWARGS)
        assert nvd.node_id == "send-email"
        assert nvd.version == "1.0.0"
        assert nvd.category == NodeCategory.MEDIA_PROCESSING
        assert nvd.execution_pattern == ExecutionPattern.LAMBDA

    def test_valid_with_optional_fields(self):
        nvd = NodeVersionDefinition(
            **_VALID_NVD_KWARGS,
            description="Sends an email",
            compute={"type": "lambda", "profile": "BACKGROUND", "timeout_seconds": 60},
            max_retries=3,
            tags=["email", "notification"],
        )
        assert nvd.compute.profile == LambdaProfile.BACKGROUND
        assert nvd.compute.timeout_seconds == 60
        assert nvd.max_retries == 3
        assert nvd.tags == ["email", "notification"]

    def test_missing_required_field_raises(self):
        with pytest.raises(ValidationError):
            NodeVersionDefinition(
                node_id="test-node",
                version="1.0.0",
                # missing runtime, category, title, execution_pattern
            )

    def test_invalid_node_id_raises(self):
        with pytest.raises(ValidationError, match="node_id"):
            NodeVersionDefinition(**{**_VALID_NVD_KWARGS, "node_id": "UPPER"})

    def test_invalid_version_raises(self):
        with pytest.raises(ValidationError, match="version"):
            NodeVersionDefinition(**{**_VALID_NVD_KWARGS, "version": "v1.0.0"})

    def test_invalid_category_raises(self):
        with pytest.raises(ValidationError):
            NodeVersionDefinition(**{**_VALID_NVD_KWARGS, "category": "unknown"})


# ---------------------------------------------------------------------------
# 3. Semver validation
# ---------------------------------------------------------------------------

_BASE_CREATE_KWARGS = {
    "node_id": "test-node",
    "version": "1.0.0",
    "category": "media_processing",
    "title": "Test",
    "execution_pattern": "lambda",
}


class TestSemverValidation:
    @pytest.mark.parametrize("ver", ["0.0.1", "1.0.0", "12.34.56", "999.999.999"])
    def test_valid_semver_accepted(self, ver: str):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "version": ver})
        assert req.version == ver

    @pytest.mark.parametrize(
        "ver",
        ["v1.0.0", "v1.0", "v1", "1.0.0-beta", "V1.0.0", "latest", ""],
    )
    def test_invalid_semver_rejected(self, ver: str):
        with pytest.raises(ValidationError, match="version"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "version": ver})


# ---------------------------------------------------------------------------
# 4. Category validation
# ---------------------------------------------------------------------------


class TestCategoryValidation:
    @pytest.mark.parametrize("cat", [c.value for c in NodeCategory])
    def test_valid_category_accepted(self, cat: str):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "category": cat})
        assert req.category == NodeCategory(cat)

    @pytest.mark.parametrize("cat", ["unknown", "ACTION", "Trigger", "", "123"])
    def test_invalid_category_rejected(self, cat: str):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "category": cat})


# ---------------------------------------------------------------------------
# 5. execution_pattern validation
# ---------------------------------------------------------------------------


class TestExecutionPatternValidation:
    @pytest.mark.parametrize("pat", [p.value for p in ExecutionPattern])
    def test_valid_pattern_accepted(self, pat: str):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "execution_pattern": pat})
        assert req.execution_pattern == ExecutionPattern(pat)

    @pytest.mark.parametrize("pat", ["docker", "LAMBDA", "step_functions", ""])
    def test_invalid_pattern_rejected(self, pat: str):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "execution_pattern": pat})


# ---------------------------------------------------------------------------
# 6. lambda_profile validation
# ---------------------------------------------------------------------------


class TestLambdaProfileValidation:
    @pytest.mark.parametrize("prof", [p.value for p in LambdaProfile])
    def test_valid_profile_accepted(self, prof: str):
        req = CreateNodeRequest(
            **{**_BASE_CREATE_KWARGS, "compute": {"type": "lambda", "profile": prof}}
        )
        assert req.compute.profile == prof

    def test_none_accepted(self):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "compute": None})
        assert req.compute is None

    @pytest.mark.parametrize("prof", ["api", "small", "EXTRA_LARGE", ""])
    def test_invalid_profile_rejected(self, prof: str):
        with pytest.raises(ValidationError):
            CreateNodeRequest(
                **{**_BASE_CREATE_KWARGS, "compute": {"type": "lambda", "profile": prof}}
            )

    @pytest.mark.parametrize(
        "old", ["lambda_profile", "memory_mb", "ephemeral_storage_mb", "default_timeout_seconds"]
    )
    def test_the_old_sizing_keys_are_refused(self, old: str):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, old: 30})


class TestComputeMatchesPattern:
    """``compute.type`` agrees with ``execution_pattern``."""

    @pytest.mark.parametrize(
        ("pattern", "compute"),
        [
            ("lambda", {"type": "lambda"}),
            ("task_token", {"type": "lambda", "timeout_seconds": 7200}),
            ("human_approval", {"type": "lambda"}),
            ("ecs_fargate", {"type": "fargate", "vcpu": 4, "memory_mb": 8192}),
            ("aws_batch", {"type": "batch", "vcpu": 4, "memory_mb": 8192}),
            ("agentcore", {"type": "agentcore", "timeout_seconds": 300}),
            ("eventbridge", None),
        ],
    )
    def test_matching_blocks_are_accepted(self, pattern: str, compute):
        req = CreateNodeRequest(
            **{**_BASE_CREATE_KWARGS, "execution_pattern": pattern, "compute": compute}
        )
        assert (req.compute.type if req.compute else None) == (compute or {}).get("type")

    @pytest.mark.parametrize(
        ("pattern", "compute"),
        [
            ("ecs_fargate", {"type": "lambda"}),
            ("lambda", {"type": "fargate", "vcpu": 4, "memory_mb": 8192}),
            ("eventbridge", {"type": "lambda"}),
        ],
    )
    def test_a_mismatched_block_is_refused(self, pattern: str, compute):
        with pytest.raises(ValidationError):
            CreateNodeRequest(
                **{**_BASE_CREATE_KWARGS, "execution_pattern": pattern, "compute": compute}
            )

    def test_an_invalid_fargate_pair_is_refused(self):
        with pytest.raises(ValidationError, match="not valid with vcpu"):
            CreateNodeRequest(
                **{
                    **_BASE_CREATE_KWARGS,
                    "execution_pattern": "ecs_fargate",
                    "compute": {"type": "fargate", "vcpu": 4, "memory_mb": 4096},
                }
            )


# ---------------------------------------------------------------------------
# 7. configSchema validation
# ---------------------------------------------------------------------------


class TestConfigSchemaIsDerived:
    """R4: ``config_schema`` is generated from ``parameters``; it is not a request key.

     (the schema is a well-formed object schema) — now by
    construction rather than by hand-written-schema validation.
    """

    def test_no_parameters_gives_empty_object_schema(self):
        req = CreateNodeRequest(**_BASE_CREATE_KWARGS)
        assert req.config_schema == {"type": "object", "properties": {}}
        assert req.default_values == {}

    def test_parameters_generate_properties_required_and_defaults(self):
        params = [
            {"name": "name", "type": "text", "label": "Name", "required": True},
            {
                "name": "count",
                "type": "number",
                "label": "Count",
                "integer": True,
                "min": 1,
                "default": 3,
            },
        ]
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "parameters": params})
        schema = req.config_schema
        assert schema["type"] == "object"
        assert schema["properties"]["name"] == {"type": "string"}
        assert schema["properties"]["count"] == {"type": "integer", "minimum": 1, "default": 3}
        assert schema["required"] == ["name"]
        assert req.default_values == {"count": 3}

    def test_hand_written_config_schema_is_refused(self):
        with pytest.raises(ValidationError, match="config_schema"):
            CreateNodeRequest(
                **{**_BASE_CREATE_KWARGS, "config_schema": {"type": "object", "properties": {}}}
            )

    def test_legacy_fields_and_default_values_are_refused(self):
        with pytest.raises(ValidationError, match="fields"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "fields": []})
        with pytest.raises(ValidationError, match="default_values"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "default_values": {}})

    def test_duplicate_parameter_names_rejected(self):
        params = [
            {"name": "a", "type": "text", "label": "A"},
            {"name": "a", "type": "boolean", "label": "A again"},
        ]
        with pytest.raises(ValidationError, match="duplicate parameter name"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "parameters": params})


# ---------------------------------------------------------------------------
# 8. CreateNodeRequest validation (numeric ranges + full construction)
# ---------------------------------------------------------------------------


class TestCreateNodeRequest:
    def test_valid_minimal_construction(self):
        req = CreateNodeRequest(**_BASE_CREATE_KWARGS)
        assert req.node_id == "test-node"
        assert req.compute is None
        assert req.max_retries == 0

    def test_default_config_schema(self):
        req = CreateNodeRequest(**_BASE_CREATE_KWARGS)
        assert req.config_schema == {"type": "object", "properties": {}}

    def test_timeout_ge_1_accepted(self):
        req = CreateNodeRequest(
            **{**_BASE_CREATE_KWARGS, "compute": {"type": "lambda", "timeout_seconds": 1}}
        )
        assert req.compute.timeout_seconds == 1

    @pytest.mark.parametrize("timeout", [0, -5])
    def test_timeout_below_1_rejected(self, timeout: int):
        with pytest.raises(ValidationError):
            CreateNodeRequest(
                **{**_BASE_CREATE_KWARGS, "compute": {"type": "lambda", "timeout_seconds": timeout}}
            )

    def test_max_retries_zero_accepted(self):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "max_retries": 0})
        assert req.max_retries == 0

    def test_max_retries_five_accepted(self):
        """Capped at the builder's clamp (R44): a larger value is refused, not clamped."""
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "max_retries": 5})
        assert req.max_retries == 5

    def test_max_retries_negative_rejected(self):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "max_retries": -1})

    def test_max_retries_six_rejected(self):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "max_retries": 6})

    def test_node_id_pattern_valid(self):
        req = CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "node_id": "my-node-01"})
        assert req.node_id == "my-node-01"

    def test_node_id_pattern_single_char_rejected(self):
        with pytest.raises(ValidationError, match="node_id"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "node_id": "a"})

    def test_node_id_uppercase_rejected(self):
        with pytest.raises(ValidationError, match="node_id"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "node_id": "MyNode"})

    def test_node_id_starts_with_digit_rejected(self):
        with pytest.raises(ValidationError, match="node_id"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "node_id": "1node"})

    def test_node_id_ends_with_dash_rejected(self):
        with pytest.raises(ValidationError, match="node_id"):
            CreateNodeRequest(**{**_BASE_CREATE_KWARGS, "node_id": "node-"})


# ---------------------------------------------------------------------------
# 9. NodeDefinition.model_validate() — hydration with snake_case keys
# ---------------------------------------------------------------------------


class TestNodeDefinitionFromDynamoItem:
    """Model_validate hydrates from snake_case items."""

    def test_extracts_business_fields(self):
        item = {
            "node_id": "send-email",
            "category": "media_processing",
            "title": "Send Email",
            "description": "Sends an email",
            "icon": "mail",
            "latest_version": "1.0.0",
            "deprecated": False,
            "deprecation_message": None,
            "execution_pattern": "lambda",
            "tags": ["email"],
            "updated_at": "2024-01-01T00:00:00Z",
        }
        nd = NodeDefinition.model_validate(item)
        assert nd.node_id == "send-email"
        assert nd.category == "media_processing"
        assert nd.title == "Send Email"
        assert nd.description == "Sends an email"
        assert nd.icon == "mail"
        assert nd.latest_version == "1.0.0"
        assert nd.deprecated is False
        assert nd.deprecation_message is None
        assert nd.execution_pattern == "lambda"
        assert nd.tags == ["email"]
        assert nd.updated_at == "2024-01-01T00:00:00Z"

    def test_ignores_dynamo_internal_keys(self):
        item = {
            "PK": "SYSTEM#NODES",
            "SK": "NODE#send-email",
            "GSI1PK": "CATEGORY#action",
            "GSI1SK": "NODE#send-email",
            "GSI2PK": "some-gsi",
            "GSI2SK": "some-gsi-sk",
            "GSI3PK": "another",
            "GSI3SK": "another-sk",
            "GSI4PK": "yet-another",
            "GSI4SK": "yet-another-sk",
            "GSI5PK": "last",
            "GSI5SK": "last-sk",
            "entity_type": "NodeDefinition",
            "node_id": "send-email",
            "category": "media_processing",
            "title": "Send Email",
        }
        nd = NodeDefinition.model_validate(item)
        assert nd.node_id == "send-email"
        assert nd.title == "Send Email"
        # InternalModel.extra="ignore" drops structural / discriminator keys
        assert not hasattr(nd, "PK")
        assert not hasattr(nd, "SK")
        assert not hasattr(nd, "GSI1PK")
        assert not hasattr(nd, "entity_type")

    def test_defaults_for_missing_fields(self):
        item = {"node_id": "minimal", "category": "trigger", "title": "Min"}
        nd = NodeDefinition.model_validate(item)
        assert nd.description == ""
        assert nd.icon == ""
        assert nd.latest_version == ""
        assert nd.deprecated is False
        assert nd.deprecation_message is None
        assert nd.tags == []
        assert nd.updated_at == ""

    def test_empty_item_uses_all_defaults(self):
        # ``node_id``, ``category`` and ``title`` have no defaults — an empty
        # dict must fail validation. Supplying them lets the rest default.
        nd = NodeDefinition.model_validate({"node_id": "", "category": "", "title": ""})
        assert nd.node_id == ""
        assert nd.category == ""
        assert nd.title == ""


# ---------------------------------------------------------------------------
# 10. NodeVersion.model_validate() — hydration with snake_case keys
# ---------------------------------------------------------------------------


class TestNodeVersionFromDynamoItem:
    """Model_validate hydrates from snake_case items."""

    def test_extracts_all_business_fields(self):
        item = {
            "node_id": "image-generation",
            "version": "1.2.0",
            "runtime": "python3.13",
            "category": "content_analysis",
            "title": "Image Generation",
            "description": "Generates images",
            "icon": "image",
            "execution_pattern": "agentcore",
            "compute": {"type": "agentcore", "timeout_seconds": 120},
            "max_retries": 3,
            "artifact_path": "s3://bucket/image-gen/1.2.0.zip",
            "connections": {"inputs": [], "outputs": []},
            "parameters": [{"name": "prompt", "type": "text", "label": "Prompt", "default": ""}],
            "config_schema": {"type": "object", "properties": {"prompt": {"type": "string"}}},
            "iam_policy": {"statements": []},
            "migration_from": {"version": "1.1.0", "automatic": True},
            "deprecated": False,
            "created_at": "2024-06-15T12:00:00Z",
        }
        nv = NodeVersion.model_validate(item)
        assert nv.node_id == "image-generation"
        assert nv.version == "1.2.0"
        assert nv.runtime == "python3.13"
        assert nv.category == "content_analysis"
        assert nv.title == "Image Generation"
        assert nv.description == "Generates images"
        assert nv.icon == "image"
        assert nv.execution_pattern == "agentcore"
        assert nv.compute == {"type": "agentcore", "timeout_seconds": 120}
        assert nv.max_retries == 3
        assert nv.artifact_path == "s3://bucket/image-gen/1.2.0.zip"
        assert nv.connections == {"inputs": [], "outputs": []}
        assert nv.parameters == [
            {"name": "prompt", "type": "text", "label": "Prompt", "default": ""}
        ]
        assert nv.config_schema["type"] == "object"
        assert nv.default_values == {"prompt": ""}
        assert nv.iam_policy == {"statements": []}
        assert nv.migration_from == {"version": "1.1.0", "automatic": True}
        assert nv.deprecated is False
        assert nv.created_at == "2024-06-15T12:00:00Z"

    def test_ignores_dynamo_internal_keys(self):
        item = {
            "PK": "SYSTEM#NODES",
            "SK": "NODE#image-generation#VERSION#1.2.0",
            "GSI1PK": "CATEGORY#ai",
            "GSI1SK": "NODE#image-generation",
            "GSI2PK": "gsi2",
            "GSI2SK": "gsi2-sk",
            "GSI3PK": "gsi3",
            "GSI3SK": "gsi3-sk",
            "GSI4PK": "gsi4",
            "GSI4SK": "gsi4-sk",
            "GSI5PK": "gsi5",
            "GSI5SK": "gsi5-sk",
            "entity_type": "NodeVersion",
            "node_id": "image-generation",
            "version": "1.2.0",
        }
        nv = NodeVersion.model_validate(item)
        assert nv.node_id == "image-generation"
        assert nv.version == "1.2.0"
        # InternalModel.extra="ignore" drops structural / discriminator keys
        assert not hasattr(nv, "PK")
        assert not hasattr(nv, "SK")
        assert not hasattr(nv, "GSI1PK")
        assert not hasattr(nv, "entity_type")

    def test_defaults_for_missing_fields(self):
        item = {"node_id": "minimal", "version": "1.0.0"}
        nv = NodeVersion.model_validate(item)
        assert nv.runtime == ""
        assert nv.category == ""
        assert nv.title == ""
        assert nv.description == ""
        assert nv.icon == ""
        assert nv.execution_pattern == ""
        assert nv.compute is None
        assert nv.max_retries == 0
        assert nv.artifact_path == ""
        assert nv.connections == {}
        assert nv.parameters == []
        assert nv.config_schema == {}
        assert nv.default_values == {}
        assert nv.iam_policy is None
        assert nv.migration_from is None
        assert nv.deprecated is False
        assert nv.created_at == ""

    def test_numeric_fields_cast_from_string(self):
        """Pydantic coerces stringy numerics (e.g. DynamoDB ``Decimal`` returns) into int."""
        item = {
            "node_id": "test",
            "version": "1.0.0",
            "max_retries": "5",
        }
        nv = NodeVersion.model_validate(item)
        assert nv.max_retries == 5

    def test_empty_item_uses_all_defaults(self):
        # ``node_id`` and ``version`` have no defaults — supply them to
        # satisfy validation; everything else defaults.
        nv = NodeVersion.model_validate({"node_id": "", "version": ""})
        assert nv.node_id == ""
        assert nv.version == ""
        assert nv.compute is None
