"""Property-based tests for the pipeline-node SSM path helpers.

Mirrors :mod:`test_node_lambda_build_ssm_paths` for the new
``SSMPaths.pipeline_node_*`` helpers added in task 12.1.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from constants import SSMPaths

# =============================================================================
# Strategies
# =============================================================================

identifier_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=20,
)
version_strategy = st.from_regex(r"[0-9]+\.[0-9]+\.[0-9]+", fullmatch=True)
environment_strategy = st.sampled_from(["dev", "staging", "prod"])


# =============================================================================
# Convention: every helper follows
#   /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/{suffix}
# =============================================================================


class TestPipelineNodeSSMPathConvention:
    """SSM paths for pipeline-node artifacts follow a single convention."""

    @settings(max_examples=100)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        node_id=identifier_strategy,
        version=version_strategy,
    )
    def test_all_helpers_follow_convention(
        self,
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> None:
        """All five helpers produce ``/{resource_prefix}/{env}/pipeline-nodes/{id}/{version}/{suffix}``."""
        base = f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}"

        assert (
            SSMPaths.pipeline_node_artifact_s3_key(resource_prefix, environment, node_id, version)
            == f"{base}/artifact-s3-key"
        )
        assert (
            SSMPaths.pipeline_node_artifact_hash(resource_prefix, environment, node_id, version)
            == f"{base}/artifact-hash"
        )
        assert (
            SSMPaths.pipeline_node_built_at(resource_prefix, environment, node_id, version)
            == f"{base}/built-at"
        )
        assert (
            SSMPaths.pipeline_node_runtime(resource_prefix, environment, node_id, version)
            == f"{base}/runtime"
        )
        assert (
            SSMPaths.pipeline_node_source_hash(resource_prefix, environment, node_id, version)
            == f"{base}/source-hash"
        )

    @settings(max_examples=50)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        node_id=identifier_strategy,
        version=version_strategy,
    )
    def test_all_helpers_start_with_slash(
        self,
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> None:
        """All paths start with the SSM-required leading slash."""
        assert SSMPaths.pipeline_node_artifact_s3_key(
            resource_prefix, environment, node_id, version
        ).startswith("/")
        assert SSMPaths.pipeline_node_artifact_hash(
            resource_prefix, environment, node_id, version
        ).startswith("/")
        assert SSMPaths.pipeline_node_built_at(
            resource_prefix, environment, node_id, version
        ).startswith("/")
        assert SSMPaths.pipeline_node_runtime(
            resource_prefix, environment, node_id, version
        ).startswith("/")
        assert SSMPaths.pipeline_node_source_hash(
            resource_prefix, environment, node_id, version
        ).startswith("/")

    @settings(max_examples=50)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        node_id=identifier_strategy,
        version=version_strategy,
    )
    def test_all_helpers_share_common_prefix(
        self,
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> None:
        """Every helper's value starts with the shared per-version prefix."""
        common = f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/"

        for helper in (
            SSMPaths.pipeline_node_artifact_s3_key,
            SSMPaths.pipeline_node_artifact_hash,
            SSMPaths.pipeline_node_built_at,
            SSMPaths.pipeline_node_runtime,
            SSMPaths.pipeline_node_source_hash,
        ):
            assert helper(resource_prefix, environment, node_id, version).startswith(common)


class TestPipelineNodeSSMPathDistinctness:
    """Each helper produces a distinct suffix — no aliasing."""

    def test_known_example(self) -> None:
        """Sanity check with concrete inputs."""
        assert (
            SSMPaths.pipeline_node_artifact_s3_key("medialake", "dev", "send-email", "2.0.0")
            == "/medialake/dev/pipeline-nodes/send-email/2.0.0/artifact-s3-key"
        )
        assert (
            SSMPaths.pipeline_node_artifact_hash("medialake", "dev", "send-email", "2.0.0")
            == "/medialake/dev/pipeline-nodes/send-email/2.0.0/artifact-hash"
        )
        assert (
            SSMPaths.pipeline_node_built_at("medialake", "dev", "send-email", "2.0.0")
            == "/medialake/dev/pipeline-nodes/send-email/2.0.0/built-at"
        )
        assert (
            SSMPaths.pipeline_node_runtime("medialake", "dev", "send-email", "2.0.0")
            == "/medialake/dev/pipeline-nodes/send-email/2.0.0/runtime"
        )
        assert (
            SSMPaths.pipeline_node_source_hash("medialake", "dev", "send-email", "2.0.0")
            == "/medialake/dev/pipeline-nodes/send-email/2.0.0/source-hash"
        )

    def test_suffixes_are_all_distinct(self) -> None:
        """The five helpers produce five different values."""
        inputs = ("medialake", "dev", "send-email", "2.0.0")
        results = {
            SSMPaths.pipeline_node_artifact_s3_key(*inputs),
            SSMPaths.pipeline_node_artifact_hash(*inputs),
            SSMPaths.pipeline_node_built_at(*inputs),
            SSMPaths.pipeline_node_runtime(*inputs),
            SSMPaths.pipeline_node_source_hash(*inputs),
        }
        assert len(results) == 5
