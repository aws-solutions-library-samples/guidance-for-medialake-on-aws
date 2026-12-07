"""Property-based tests for configuration merger.

Tests the correctness properties of the ConfigMerger,
including deep merge override behavior.

"""

from hypothesis import given, settings
from hypothesis import strategies as st

from config.merger import ConfigMerger

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Strategy for simple JSON-compatible values (no nested dicts)
simple_value_strategy = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=1000),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-1000, max_value=1000),
    st.text(min_size=0, max_size=50),
    st.lists(st.integers(min_value=-100, max_value=100), max_size=5),
)

# Strategy for flat dictionaries (no nesting)
flat_dict_strategy = st.dictionaries(
    keys=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
    values=simple_value_strategy,
    max_size=5,
)


# Recursive strategy for nested dictionaries
@st.composite
def nested_dict_strategy(draw, max_depth: int = 3):
    """Generate nested dictionaries up to max_depth."""
    if max_depth <= 0:
        return draw(flat_dict_strategy)

    # Mix of simple values and nested dicts at reduced depth
    def make_nested():
        return nested_dict_strategy(max_depth=max_depth - 1)

    value_strategy = st.one_of(
        simple_value_strategy,
        st.deferred(make_nested),
    )

    return draw(
        st.dictionaries(
            keys=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
            values=value_strategy,
            max_size=5,
        )
    )


# =============================================================================
# Deep Merge Override Behavior
# =============================================================================


class TestDeepMergeOverrideBehavior:
    """Deep Merge Override Behavior.

    For any two configuration dictionaries where both contain the same key path,
    the merged result SHALL contain the value from the later dictionary.
    For any nested dictionaries, the merge SHALL be recursive (deep merge, not shallow).

    **Deep Merge Override Behavior**
    """

    @settings(max_examples=100)
    @given(
        key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        base_value=simple_value_strategy,
        override_value=simple_value_strategy,
    )
    def test_override_replaces_base_value(self, key: str, base_value, override_value):
        """Override value replaces base value for same key."""
        base = {key: base_value}
        override = {key: override_value}

        result = ConfigMerger.deep_merge(base, override)

        assert result[key] == override_value

    @settings(max_examples=100)
    @given(
        base_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        override_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        base_value=simple_value_strategy,
        override_value=simple_value_strategy,
    )
    def test_non_overlapping_keys_preserved(
        self, base_key: str, override_key: str, base_value, override_value
    ):
        """Non-overlapping keys from both dicts are preserved."""
        # Ensure keys are different
        if base_key == override_key:
            override_key = override_key + "_override"

        base = {base_key: base_value}
        override = {override_key: override_value}

        result = ConfigMerger.deep_merge(base, override)

        assert result[base_key] == base_value
        assert result[override_key] == override_value

    @settings(max_examples=100)
    @given(
        outer_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        inner_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        base_inner_value=simple_value_strategy,
        override_inner_value=simple_value_strategy,
    )
    def test_nested_dicts_merged_recursively(
        self, outer_key: str, inner_key: str, base_inner_value, override_inner_value
    ):
        """Nested dictionaries are merged recursively, not replaced."""
        # Create nested structures with different inner keys
        base_inner_key = inner_key + "_base"
        override_inner_key = inner_key + "_override"

        base = {outer_key: {base_inner_key: base_inner_value}}
        override = {outer_key: {override_inner_key: override_inner_value}}

        result = ConfigMerger.deep_merge(base, override)

        # Both inner keys should be present (deep merge)
        assert outer_key in result
        assert base_inner_key in result[outer_key]
        assert override_inner_key in result[outer_key]
        assert result[outer_key][base_inner_key] == base_inner_value
        assert result[outer_key][override_inner_key] == override_inner_value

    @settings(max_examples=100)
    @given(
        outer_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        inner_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        base_value=simple_value_strategy,
        override_value=simple_value_strategy,
    )
    def test_nested_same_key_override(
        self, outer_key: str, inner_key: str, base_value, override_value
    ):
        """Same key in nested dict is overridden by later value."""
        base = {outer_key: {inner_key: base_value}}
        override = {outer_key: {inner_key: override_value}}

        result = ConfigMerger.deep_merge(base, override)

        assert result[outer_key][inner_key] == override_value

    @settings(max_examples=100)
    @given(
        key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10),
        base_list=st.lists(st.integers(min_value=-100, max_value=100), max_size=5),
        override_list=st.lists(st.integers(min_value=-100, max_value=100), max_size=5),
    )
    def test_lists_replaced_not_merged(self, key: str, base_list: list, override_list: list):
        """Lists are replaced entirely, not merged element-by-element."""
        base = {key: base_list}
        override = {key: override_list}

        result = ConfigMerger.deep_merge(base, override)

        assert result[key] == override_list

    def test_empty_base_returns_override(self):
        """Empty base dict returns copy of override."""
        override = {"key": "value", "nested": {"inner": 123}}

        result = ConfigMerger.deep_merge({}, override)

        assert result == override
        # Verify it's a copy, not the same object
        assert result is not override

    def test_empty_override_returns_base(self):
        """Empty override dict returns copy of base."""
        base = {"key": "value", "nested": {"inner": 123}}

        result = ConfigMerger.deep_merge(base, {})

        assert result == base
        # Verify it's a copy, not the same object
        assert result is not base

    def test_both_empty_returns_empty(self):
        """Both empty dicts returns empty dict."""
        result = ConfigMerger.deep_merge({}, {})
        assert result == {}

    @settings(max_examples=100)
    @given(base=nested_dict_strategy(), override=nested_dict_strategy())
    def test_merge_produces_valid_dict(self, base: dict, override: dict):
        """Merge always produces a valid dictionary."""
        result = ConfigMerger.deep_merge(base, override)

        assert isinstance(result, dict)
        # All override keys should be in result
        for key in override:
            assert key in result

    def test_three_level_deep_merge(self):
        """Three levels of nesting are merged correctly."""
        base = {"a": {"b": {"c": 1, "d": 2}}}
        override = {"a": {"b": {"c": 10, "e": 3}}}

        result = ConfigMerger.deep_merge(base, override)

        assert result["a"]["b"]["c"] == 10  # Overridden
        assert result["a"]["b"]["d"] == 2  # Preserved from base
        assert result["a"]["b"]["e"] == 3  # Added from override


# =============================================================================
# ConfigMerger.merge_all Tests
# =============================================================================


class TestMergeAll:
    """Tests for ConfigMerger.merge_all method."""

    def test_merge_all_layer_order(self):
        """Layers are merged in correct order (later overrides earlier)."""
        merger = ConfigMerger()

        code_defaults = {"deployment": {"name": "default", "prefix": "df"}}
        shared_base = {"deployment": {"name": "medialake"}}
        environment_base = {"deployment": {"prefix": "dev"}}
        pipelines = {}
        agents = {}

        result = merger.merge_all(
            code_defaults=code_defaults,
            shared_base=shared_base,
            environment_base=environment_base,
            pipelines=pipelines,
            agents=agents,
        )

        # shared_base overrides code_defaults for 'name'
        assert result["deployment"]["name"] == "medialake"
        # environment_base overrides code_defaults for 'prefix'
        assert result["deployment"]["prefix"] == "dev"

    def test_merge_all_pipelines_merged_into_section(self):
        """Pipelines are merged into the 'pipelines' section."""
        merger = ConfigMerger()

        code_defaults = {"pipelines": {"ingestion": {"batch_size": 50}}}
        shared_base = {}
        environment_base = {}
        pipelines = {"ingestion": {"batch_size": 100}, "processing": {"parallelism": 4}}
        agents = {}

        result = merger.merge_all(
            code_defaults=code_defaults,
            shared_base=shared_base,
            environment_base=environment_base,
            pipelines=pipelines,
            agents=agents,
        )

        assert result["pipelines"]["ingestion"]["batch_size"] == 100
        assert result["pipelines"]["processing"]["parallelism"] == 4

    def test_merge_all_agents_merged_into_section(self):
        """Agents are merged into the 'agents' section."""
        merger = ConfigMerger()

        code_defaults = {"agents": {"metadata_extraction": {"model_version": "v0.9"}}}
        shared_base = {}
        environment_base = {}
        pipelines = {}
        agents = {"metadata_extraction": {"model_version": "v1.0"}, "analysis": {"timeout": 60}}

        result = merger.merge_all(
            code_defaults=code_defaults,
            shared_base=shared_base,
            environment_base=environment_base,
            pipelines=pipelines,
            agents=agents,
        )

        assert result["agents"]["metadata_extraction"]["model_version"] == "v1.0"
        assert result["agents"]["analysis"]["timeout"] == 60

    def test_merge_all_empty_layers_handled(self):
        """Empty layers don't cause errors."""
        merger = ConfigMerger()

        result = merger.merge_all(
            code_defaults={},
            shared_base={},
            environment_base={},
            pipelines={},
            agents={},
        )

        assert result == {}

    def test_merge_all_full_example(self):
        """Full example with all layers populated."""
        merger = ConfigMerger()

        code_defaults = {
            "deployment": {"name": "default", "enable_encryption": True},
            "infrastructure": {"lambda": {"memory_mb": 128}},
            "pipelines": {"ingestion": {"batch_size": 10}},
            "agents": {"metadata_extraction": {"model_version": "v0.1"}},
        }
        shared_base = {
            "deployment": {"name": "medialake", "prefix": "ml"},
            "infrastructure": {"lambda": {"memory_mb": 256, "timeout_seconds": 60}},
        }
        environment_base = {
            "deployment": {"prefix": "dev"},
            "infrastructure": {"lambda": {"memory_mb": 512}},
        }
        pipelines = {"ingestion": {"batch_size": 100, "parallelism": 4}}
        agents = {"metadata_extraction": {"model_version": "v1.0", "confidence_threshold": 0.8}}

        result = merger.merge_all(
            code_defaults=code_defaults,
            shared_base=shared_base,
            environment_base=environment_base,
            pipelines=pipelines,
            agents=agents,
        )

        # Verify merge order
        assert result["deployment"]["name"] == "medialake"  # From shared_base
        assert result["deployment"]["prefix"] == "dev"  # From environment_base
        assert result["deployment"]["enable_encryption"] is True  # From code_defaults
        assert result["infrastructure"]["lambda"]["memory_mb"] == 512  # From environment_base
        assert result["infrastructure"]["lambda"]["timeout_seconds"] == 60  # From shared_base
        assert result["pipelines"]["ingestion"]["batch_size"] == 100  # From pipelines
        assert result["pipelines"]["ingestion"]["parallelism"] == 4  # From pipelines
        assert result["agents"]["metadata_extraction"]["model_version"] == "v1.0"  # From agents
        assert result["agents"]["metadata_extraction"]["confidence_threshold"] == 0.8  # From agents
