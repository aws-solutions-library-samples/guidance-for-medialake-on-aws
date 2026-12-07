"""Property-based tests for S3 artifact pre-flight.

Before provisioning any Lambda, HeadObject on all S3 URIs; missing artifacts
raise ``DEPLOY_002`` before any resources created.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
)
from infra.provisioner import (
    DEPLOY_002,
    MissingArtifactError,
    PipelineProvisioner,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Node types: kebab-case identifiers
node_type_strategy = st.from_regex(r"[a-z]{3,10}-[a-z]{3,10}", fullmatch=True)

# S3 bucket names: simplified valid bucket names
s3_bucket_strategy = st.from_regex(r"[a-z]{3,12}-bucket", fullmatch=True)

# S3 key paths: simplified valid keys
s3_key_strategy = st.from_regex(r"[a-z]{3,10}/package\.zip", fullmatch=True)


# Composite strategy: generate a valid S3 URI from bucket + key
@st.composite
def s3_uri_strategy(draw: st.DrawFn) -> str:
    bucket = draw(s3_bucket_strategy)
    key = draw(s3_key_strategy)
    return f"s3://{bucket}/{key}"


# Composite strategy: generate a dict of node_type → S3 URI (1–10 entries)
@st.composite
def node_packages_strategy(draw: st.DrawFn) -> dict[str, str]:
    n = draw(st.integers(min_value=1, max_value=10))
    types = draw(st.lists(node_type_strategy, min_size=n, max_size=n, unique=True))
    uris = [draw(s3_uri_strategy()) for _ in range(n)]
    return dict(zip(types, uris, strict=False))


# Strategy: index of the failing node in the packages dict
def failing_index_strategy(packages: dict[str, str]) -> st.SearchStrategy[int]:
    return st.integers(min_value=0, max_value=len(packages) - 1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client_error(code: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "test error"}},
        "HeadObject",
    )


def _make_provisioner(s3_client: MagicMock) -> PipelineProvisioner:
    return PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="test",
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        iam_client=MagicMock(),
        sqs_client=MagicMock(),
        events_client=MagicMock(),
        s3_client=s3_client,
    )


def _make_node(node_type: str, alias: str) -> NodeConfig:
    return NodeConfig(
        instance_id=f"n_{hash(node_type) & 0xFFFFFFFF:08x}",
        node_type=node_type,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestS3ArtifactPreFlight:
    """S3 Artifact Pre-Flight."""

    # ------------------------------------------------------------------
    # All HeadObject succeed → no error raised
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(packages=node_packages_strategy())
    def test_all_artifacts_exist_no_error(self, packages):
        """

        For any set of valid S3 URIs where HeadObject succeeds,
        _validate_artifact_uris() does not raise.
        """
        s3_client = MagicMock()
        s3_client.head_object.return_value = {}
        provisioner = _make_provisioner(s3_client)

        # Should not raise
        provisioner._validate_artifact_uris(packages)

        # HeadObject called once per URI
        assert s3_client.head_object.call_count == len(packages)

    # ------------------------------------------------------------------
    # At least one HeadObject 404 → DEPLOY_002
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        packages=node_packages_strategy(),
        data=st.data(),
    )
    def test_missing_artifact_raises_deploy_002(self, packages, data):
        """

        For any set of S3 URIs where at least one HeadObject fails
        with 404, _validate_artifact_uris() raises MissingArtifactError
        with code DEPLOY_002.
        """
        fail_idx = data.draw(st.integers(min_value=0, max_value=len(packages) - 1))
        keys = list(packages.keys())
        failing_node_type = keys[fail_idx]

        s3_client = MagicMock()
        # Build side_effect list: succeed for all except the failing node
        responses = []
        for nt in keys:
            if nt == failing_node_type:
                responses.append(_make_client_error("404"))
            else:
                responses.append({})

        s3_client.head_object.side_effect = responses

        provisioner = _make_provisioner(s3_client)

        with pytest.raises(MissingArtifactError) as exc_info:
            provisioner._validate_artifact_uris(packages)

        assert exc_info.value.code == DEPLOY_002

    # ------------------------------------------------------------------
    # Pre-flight fails → no resources created
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(packages=node_packages_strategy())
    def test_preflight_failure_prevents_resource_creation(self, packages):
        """

        When S3 pre-flight fails, no Lambda/SFN/IAM resources are
        created (verify mock call counts are 0).
        """
        s3_client = MagicMock()
        # First HeadObject call fails with 404
        s3_client.head_object.side_effect = _make_client_error("404")

        lambda_client = MagicMock()
        sfn_client = MagicMock()
        iam_client = MagicMock()

        provisioner = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix="mlake",
            environment="test",
            sfn_client=sfn_client,
            lambda_client=lambda_client,
            iam_client=iam_client,
            sqs_client=MagicMock(),
            events_client=MagicMock(),
            s3_client=s3_client,
        )

        # Build a config with nodes matching the packages
        nodes = [_make_node(nt, nt.replace("-", "_")) for nt in packages]
        config = PipelineConfiguration(nodes=nodes, edges=[])

        with pytest.raises(MissingArtifactError):
            provisioner.provision_pipeline(
                pipeline_id="pipe-test",
                tenant_id="tenant-a",
                caller_tenant_id="tenant-a",
                configuration=config,
                event_bus_name="test-bus",
                node_packages=packages,
            )

        # No AWS resources should have been created
        lambda_client.create_function.assert_not_called()
        sfn_client.create_state_machine.assert_not_called()
        iam_client.create_role.assert_not_called()
