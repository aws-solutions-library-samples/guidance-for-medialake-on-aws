"""The runtime constants and node gate for the AgentCore Web Search grant.

Two properties carry the safety of the gate, and both are the kind a
reasonable-looking refactor breaks silently:

1. **Unknown withholds.** ``None`` or an empty node set never attaches the grant.
2. **Exact membership.** Only ``web-search`` and ``classify-entities-web`` qualify; a prefix
   would hand the grant to any future ``classify-entities-*`` node.

"""

import pytest

from shared_utilities.web_search_features import (
    WEB_SEARCH_ACTIONS,
    WEB_SEARCH_NODE_TYPES,
    WEB_SEARCH_TOOL_ID,
    pipeline_needs_web_search,
    web_search_tool_arn,
)


class TestWebSearchToolArn:
    @pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
    def test_the_arn_names_the_managed_tool_in_the_region(self, region):
        # The account field is the literal "aws": the tool is AWS-managed.
        assert web_search_tool_arn(region) == (
            f"arn:aws:bedrock-agentcore:{region}:aws:tool/web-search.v1"
        )

    def test_the_partition_is_an_argument(self):
        assert web_search_tool_arn("us-gov-west-1", partition="aws-us-gov") == (
            "arn:aws-us-gov:bedrock-agentcore:us-gov-west-1:aws:tool/web-search.v1"
        )

    def test_the_tool_id_is_the_versioned_web_search_tool(self):
        assert WEB_SEARCH_TOOL_ID == "web-search.v1"
        assert web_search_tool_arn("us-east-1").endswith(f":tool/{WEB_SEARCH_TOOL_ID}")


class TestWebSearchActions:
    def test_exactly_the_one_call_the_node_makes(self):
        assert WEB_SEARCH_ACTIONS == ("bedrock-agentcore:InvokeWebSearch",)

    def test_no_wildcard_and_only_the_agentcore_prefix(self):
        for action in WEB_SEARCH_ACTIONS:
            assert "*" not in action
            assert action.startswith("bedrock-agentcore:")


class TestPipelineNeedsWebSearch:
    def test_the_node_set_is_exactly_the_two_search_nodes(self):
        assert frozenset({"web-search", "classify-entities-web"}) == WEB_SEARCH_NODE_TYPES

    @pytest.mark.parametrize(
        "node_types",
        [
            {"s3-copy", "classify-entities-web"},
            ["s3-copy", "classify-entities-web"],
            ("classify-entities-web",),
            frozenset({"classify-entities-web"}),
            {"web-search"},
        ],
    )
    def test_any_iterable_containing_the_node_qualifies(self, node_types):
        assert pipeline_needs_web_search(node_types) is True

    @pytest.mark.parametrize("node_types", [None, set(), [], (), {}])
    def test_unknown_or_empty_withholds(self, node_types):
        """A caller that cannot name the pipeline's nodes has not established
        that it needs web search. Granting on "unknown" would make the gate
        decorative."""
        assert pipeline_needs_web_search(node_types) is False

    @pytest.mark.parametrize(
        "node_type",
        [
            "classify-entities",
            "classify-entities-web-x",
            "web-search-x",
            "web",
            "classify-entities-webs",
            "Classify-Entities-Web",
            " classify-entities-web",
            "collect-entities",
            "face-detect",
        ],
    )
    def test_look_alike_names_do_not_qualify(self, node_type):
        # Exact membership, never a prefix or a case-folded match.
        assert pipeline_needs_web_search({node_type, "s3-copy"}) is False
