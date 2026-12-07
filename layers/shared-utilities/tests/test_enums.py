"""Tests for enums module — AssetStatus, PipelineDeploymentStatus, PipelineExecutionStatus."""

from __future__ import annotations

from shared_utilities.enums import AssetStatus, PipelineDeploymentStatus, PipelineExecutionStatus


class TestAssetStatus:
    """Test AssetStatus enum."""

    def test_values_are_lowercase(self):
        for member in AssetStatus:
            assert member.value == member.value.lower()

    def test_string_comparison(self):
        assert AssetStatus.ACTIVE == "active"
        assert AssetStatus.DRAFT == "draft"

    def test_member_count(self):
        # 12 statuses since STAGED (portal-staging: queued for review before
        # activation) joined the vocabulary.
        assert len(AssetStatus) == 12


class TestPipelineDeploymentStatus:
    """Test PipelineDeploymentStatus enum."""

    def test_values_are_lowercase(self):
        for member in PipelineDeploymentStatus:
            assert member.value == member.value.lower()

    def test_key_statuses_exist(self):
        assert PipelineDeploymentStatus.DEPLOYED == "deployed"
        assert PipelineDeploymentStatus.FAILED == "failed"


class TestPipelineExecutionStatus:
    """Test PipelineExecutionStatus enum."""

    def test_values_are_lowercase(self):
        for member in PipelineExecutionStatus:
            assert member.value == member.value.lower()

    def test_terminal_statuses(self):
        assert PipelineExecutionStatus.SUCCEEDED == "succeeded"
        assert PipelineExecutionStatus.FAILED == "failed"
