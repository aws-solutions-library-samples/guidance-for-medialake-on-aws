"""Integration tests for Nodes service — DynamoDB key leakage prevention.

Tests the full strip_dynamo_keys → Model.model_validate → ResponseModel.from_domain
→ model_dump(by_alias=True) chain for NodeDefinition and NodeVersion entities.

Post–snake_case refactor the DynamoDB storage shape matches the
``InternalModel`` field names exactly, so hydration uses
``Model.model_validate(item)`` with ``extra="ignore"`` dropping any
structural keys that slipped past ``strip_dynamo_keys``.

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from nodes.api.models import NodeSummaryResponse, NodeVersionResponse
from nodes.domain.models import NodeDefinition, NodeVersion
from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys

# The full set of DynamoDB internal keys that must never appear in responses
_ALL_INTERNAL_KEYS: frozenset[str] = _DYNAMO_INTERNAL_KEYS  # PK, SK, GSI1PK..GSI5SK, entityType

# Strategy for random non-empty text values
_text = st.text(min_size=1, max_size=50, alphabet=st.characters(categories=("L", "N", "Zs")))

# Strategy for random internal key values
_key_val = st.text(min_size=1, max_size=100, alphabet=st.characters(categories=("L", "N", "P")))


@st.composite
def node_definition_dynamo_items(draw: st.DrawFn) -> dict:
    """Generate a DynamoDB item for a NodeDefinition with all internal keys + random business fields (snake_case)."""
    item: dict = {}
    # All 13 DynamoDB internal keys with random values
    item["PK"] = draw(_key_val)
    item["SK"] = draw(_key_val)
    item["GSI1PK"] = draw(_key_val)
    item["GSI1SK"] = draw(_key_val)
    item["GSI2PK"] = draw(_key_val)
    item["GSI2SK"] = draw(_key_val)
    item["GSI3PK"] = draw(_key_val)
    item["GSI3SK"] = draw(_key_val)
    item["GSI4PK"] = draw(_key_val)
    item["GSI4SK"] = draw(_key_val)
    item["GSI5PK"] = draw(_key_val)
    item["GSI5SK"] = draw(_key_val)
    # entity_type is a storage discriminator (snake_case); `InternalModel.extra="ignore"`
    # drops it during hydration.
    item["entity_type"] = draw(st.sampled_from(["NodeDefinition", "NodeVersion", "Unknown"]))

    # Business fields (snake_case to match the refactored storage shape)
    item["node_id"] = draw(_text)
    item["category"] = draw(
        st.sampled_from(["trigger", "media_processing", "content_analysis", "flow"])
    )
    item["title"] = draw(_text)
    item["description"] = draw(_text)
    item["icon"] = draw(_text)
    item["latest_version"] = draw(_text)
    item["deprecated"] = draw(st.booleans())
    item["execution_pattern"] = draw(st.sampled_from(["lambda", "ecs_fargate", "agentcore"]))
    item["tags"] = draw(st.lists(_text, max_size=5))
    item["updated_at"] = draw(_text)
    return item


@st.composite
def node_version_dynamo_items(draw: st.DrawFn) -> dict:
    """Generate a DynamoDB item for a NodeVersion with all internal keys + random business fields (snake_case)."""
    item: dict = {}
    # All 13 DynamoDB internal keys with random values
    item["PK"] = draw(_key_val)
    item["SK"] = draw(_key_val)
    item["GSI1PK"] = draw(_key_val)
    item["GSI1SK"] = draw(_key_val)
    item["GSI2PK"] = draw(_key_val)
    item["GSI2SK"] = draw(_key_val)
    item["GSI3PK"] = draw(_key_val)
    item["GSI3SK"] = draw(_key_val)
    item["GSI4PK"] = draw(_key_val)
    item["GSI4SK"] = draw(_key_val)
    item["GSI5PK"] = draw(_key_val)
    item["GSI5SK"] = draw(_key_val)
    item["entity_type"] = draw(st.sampled_from(["NodeVersion", "NodeDefinition", "Unknown"]))

    # Business fields (snake_case)
    item["node_id"] = draw(_text)
    item["version"] = draw(_text)
    item["runtime"] = draw(_text)
    item["category"] = draw(
        st.sampled_from(["trigger", "media_processing", "content_analysis", "flow"])
    )
    item["title"] = draw(_text)
    item["description"] = draw(_text)
    item["icon"] = draw(_text)
    item["execution_pattern"] = draw(st.sampled_from(["lambda", "ecs_fargate", "agentcore"]))
    item["compute"] = draw(
        st.one_of(
            st.none(),
            st.fixed_dictionaries(
                {
                    "type": st.just("lambda"),
                    "profile": st.sampled_from(["API", "BACKGROUND", "HEAVY"]),
                    "timeout_seconds": st.integers(min_value=1, max_value=900),
                }
            ),
        )
    )
    item["max_retries"] = draw(st.integers(min_value=0, max_value=5))
    item["artifact_path"] = draw(_text)
    item["connections"] = draw(st.fixed_dictionaries({}))
    item["parameters"] = draw(st.just([]))
    item["config_schema"] = draw(st.just({"type": "object", "properties": {}}))
    item["deprecated"] = draw(st.booleans())
    item["created_at"] = draw(_text)
    return item


class TestNodeDefinitionPipelineNoLeakage:
    """Property: For any DynamoDB item with internal keys, the NodeDefinition
    pipeline (strip → model_validate → NodeSummaryResponse.from_domain → model_dump)
    produces ZERO internal keys in the output.

    """

    @settings(max_examples=50)
    @given(raw_item=node_definition_dynamo_items())
    def test_list_endpoint_no_leakage(self, raw_item: dict) -> None:
        """NodeDefinition pipeline (list endpoint response) leaks zero internal keys."""
        # Layer 1: strip_dynamo_keys
        cleaned = strip_dynamo_keys(raw_item)
        # Layer 2: InternalModel validation — extra="ignore" drops any leftover
        # structural keys (entity_type in snake_case, etc.)
        domain = NodeDefinition.model_validate(cleaned)
        # Layer 3: response model with extra="ignore" + camelCase
        response = NodeSummaryResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        # Assert ZERO internal keys in final output
        leaked = _ALL_INTERNAL_KEYS & set(output.keys())
        assert leaked == set(), f"Internal keys leaked into list response: {leaked}"


class TestNodeVersionPipelineNoLeakage:
    """Property: For any DynamoDB item with internal keys, the NodeVersion
    pipeline (strip → model_validate → NodeVersionResponse.from_domain → model_dump)
    produces ZERO internal keys in the output.

    """

    @settings(max_examples=50)
    @given(raw_item=node_version_dynamo_items())
    def test_detail_endpoint_no_leakage(self, raw_item: dict) -> None:
        """NodeVersion pipeline (detail endpoint response) leaks zero internal keys."""
        # Layer 1: strip_dynamo_keys
        cleaned = strip_dynamo_keys(raw_item)
        # Layer 2: InternalModel validation
        domain = NodeVersion.model_validate(cleaned)
        # Layer 3: response model with extra="ignore" + camelCase
        response = NodeVersionResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        # Assert ZERO internal keys in final output
        leaked = _ALL_INTERNAL_KEYS & set(output.keys())
        assert leaked == set(), f"Internal keys leaked into detail response: {leaked}"

    @settings(max_examples=50)
    @given(raw_item=node_version_dynamo_items())
    def test_version_detail_endpoint_no_leakage(self, raw_item: dict) -> None:
        """NodeVersion pipeline (version detail endpoint response) leaks zero internal keys.

        Same pipeline as detail but represents GET /nodes/{nodeId}/versions/{version}.
        """
        # Layer 1: strip_dynamo_keys
        cleaned = strip_dynamo_keys(raw_item)
        # Layer 2: InternalModel validation
        domain = NodeVersion.model_validate(cleaned)
        # Layer 3: response model with extra="ignore" + camelCase
        response = NodeVersionResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        # Assert ZERO internal keys in final output
        leaked = _ALL_INTERNAL_KEYS & set(output.keys())
        assert leaked == set(), f"Internal keys leaked into version detail response: {leaked}"
