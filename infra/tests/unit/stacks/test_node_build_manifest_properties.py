"""Property-based tests for NodeBuildStack manifest completeness.

Tests that _generate_build_manifest() produces exactly one entry per
NodeLambdaBuildDef with matching fields, no missing or duplicated entries.

**Manifest completeness**
"""

from __future__ import annotations

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.node_build_stack import NodeBuildStack, NodeBuildStackProps, NodeLambdaBuildDef

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid identifiers matching the design doc alphabet constraints
service_name_strategy = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz-",
    min_size=1,
    max_size=20,
)

function_name_strategy = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz-",
    min_size=1,
    max_size=30,
)

source_path_strategy = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz/",
    min_size=1,
    max_size=50,
)

entry_point_strategy = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz/",
    min_size=1,
    max_size=30,
)

build_def_strategy = st.builds(
    NodeLambdaBuildDef,
    service_name=service_name_strategy,
    function_name=function_name_strategy,
    source_path=source_path_strategy,
    entry_point=entry_point_strategy,
)


# =============================================================================
# Helpers
# =============================================================================


def _generate_manifest(builds: list[NodeLambdaBuildDef]) -> dict:
    """Call _generate_build_manifest via a minimal stack with triggers disabled."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    helper_stack = Stack(app, "HelperStack", env=env)
    bucket = s3.Bucket(helper_stack, "Bucket")

    props = NodeBuildStackProps(
        environment="dev",
        resource_prefix="test",
        artifact_bucket=bucket,
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=False,
        lambda_builds=builds,
    )
    stack = NodeBuildStack(app, "ManifestTestStack", props=props, env=env)
    return stack._manifest


# =============================================================================
# Manifest Completeness
# =============================================================================


class TestManifestCompleteness:
    """Manifest completeness.

    For any list of NodeLambdaBuildDef entries, the generated manifest SHALL
    contain exactly one entry per build def with matching name, service, entry,
    and handler fields. No entries shall be missing or duplicated.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        builds=st.lists(
            build_def_strategy,
            min_size=0,
            max_size=10,
            unique_by=lambda b: (b.service_name, b.function_name),
        )
    )
    def test_manifest_entry_count_matches_input(
        self,
        builds: list[NodeLambdaBuildDef],
    ):
        """Manifest contains exactly one entry per NodeLambdaBuildDef — no missing, no extra."""
        manifest = _generate_manifest(builds)
        assert len(manifest["functions"]) == len(builds)

    @settings(max_examples=50, deadline=None)
    @given(
        builds=st.lists(
            build_def_strategy,
            min_size=1,
            max_size=10,
            unique_by=lambda b: (b.service_name, b.function_name),
        )
    )
    def test_manifest_fields_match_build_defs(
        self,
        builds: list[NodeLambdaBuildDef],
    ):
        """Each manifest entry has service, name, sourcePath, entry matching its NodeLambdaBuildDef."""
        manifest = _generate_manifest(builds)

        for i, build_def in enumerate(builds):
            entry = manifest["functions"][i]
            assert entry["service"] == build_def.service_name
            assert entry["name"] == build_def.function_name
            assert entry["sourcePath"] == build_def.source_path
            assert entry["entry"] == build_def.entry_point

    @settings(max_examples=50, deadline=None)
    @given(
        builds=st.lists(
            build_def_strategy,
            min_size=1,
            max_size=10,
            unique_by=lambda b: (b.service_name, b.function_name),
        )
    )
    def test_manifest_handler_always_index_handler(
        self,
        builds: list[NodeLambdaBuildDef],
    ):
        """Every manifest entry uses 'index.handler' regardless of input."""
        manifest = _generate_manifest(builds)

        for entry in manifest["functions"]:
            assert entry["handler"] == "index.handler"

    @settings(max_examples=50, deadline=None)
    @given(
        builds=st.lists(
            build_def_strategy,
            min_size=0,
            max_size=10,
            unique_by=lambda b: (b.service_name, b.function_name),
        )
    )
    def test_manifest_has_functions_key(
        self,
        builds: list[NodeLambdaBuildDef],
    ):
        """Manifest always contains a 'functions' key with a list value."""
        manifest = _generate_manifest(builds)
        assert "functions" in manifest
        assert isinstance(manifest["functions"], list)

    @settings(max_examples=50, deadline=None)
    @given(
        builds=st.lists(
            build_def_strategy,
            min_size=1,
            max_size=10,
            unique_by=lambda b: (b.service_name, b.function_name),
        )
    )
    def test_manifest_entries_have_exactly_five_keys(
        self,
        builds: list[NodeLambdaBuildDef],
    ):
        """Each manifest entry has exactly five keys: service, name, sourcePath, entry, handler."""
        manifest = _generate_manifest(builds)

        expected_keys = {"service", "name", "sourcePath", "entry", "handler"}
        for entry in manifest["functions"]:
            assert set(entry.keys()) == expected_keys
