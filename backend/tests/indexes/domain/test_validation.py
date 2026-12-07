"""Unit tests for search index domain validation."""

import pytest

from indexes.domain.models import IndexStatus
from indexes.domain.validation import validate_physical_name_no_sys, validate_status_transition


class TestValidateStatusTransition:
    """Test validate_status_transition accepts valid and rejects invalid transitions."""

    @pytest.mark.parametrize(
        "current,target",
        [
            (IndexStatus.PENDING, IndexStatus.CREATING),
            (IndexStatus.CREATING, IndexStatus.ACTIVE),
            (IndexStatus.CREATING, IndexStatus.FAILED),
            (IndexStatus.FAILED, IndexStatus.PENDING),
            (IndexStatus.ACTIVE, IndexStatus.DEACTIVATED),
            (IndexStatus.ACTIVE, IndexStatus.DELETING),
            (IndexStatus.DEACTIVATED, IndexStatus.ACTIVE),
            (IndexStatus.DEACTIVATED, IndexStatus.DELETING),
            (IndexStatus.DELETING, IndexStatus.DELETED),
        ],
    )
    def test_valid_transitions(self, current, target):
        """Valid transitions should not raise."""
        validate_status_transition(current, target)

    @pytest.mark.parametrize(
        "current,target",
        [
            (IndexStatus.PENDING, IndexStatus.ACTIVE),
            (IndexStatus.ACTIVE, IndexStatus.PENDING),
            (IndexStatus.DELETED, IndexStatus.PENDING),
            (IndexStatus.CREATING, IndexStatus.DELETING),
            (IndexStatus.FAILED, IndexStatus.ACTIVE),
            (IndexStatus.DELETING, IndexStatus.ACTIVE),
            (IndexStatus.DELETED, IndexStatus.CREATING),
            (IndexStatus.PENDING, IndexStatus.DELETED),
        ],
    )
    def test_invalid_transitions_raise(self, current, target):
        """Invalid transitions should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid status transition"):
            validate_status_transition(current, target)

    def test_self_transition_rejected(self):
        """Transitioning to the same status should be rejected."""
        for status in IndexStatus:
            with pytest.raises(ValueError):
                validate_status_transition(status, status)


class TestValidatePhysicalNameNoSys:
    """Test validate_physical_name_no_sys rejects names with reserved 'sys' segment."""

    @pytest.mark.parametrize(
        "name",
        [
            "tenant-123-keyword-sidx-abc",
            "my-index-name",
            "default-keyword-assets",
            "tenant-vector-sidx-550e8400",
            "system-keyword-index",
            "analysis-keyword-data",
        ],
    )
    def test_valid_names_pass(self, name):
        """Names without the 'sys' segment should not raise."""
        validate_physical_name_no_sys(name)

    @pytest.mark.parametrize(
        "name",
        [
            "sys-keyword-assets",
            "tenant-123-sys-keyword-assets",
            "default-sys-vector-video",
            "abc-sys-def",
        ],
    )
    def test_names_with_sys_segment_rejected(self, name):
        """Names containing 'sys' as a segment should raise ValueError."""
        with pytest.raises(ValueError, match="reserved 'sys' segment"):
            validate_physical_name_no_sys(name)

    def test_sys_at_start_rejected(self):
        """Names starting with 'sys-' should be rejected."""
        with pytest.raises(ValueError):
            validate_physical_name_no_sys("sys-keyword-assets")

    def test_sys_in_middle_rejected(self):
        """Names with '-sys-' in the middle should be rejected."""
        with pytest.raises(ValueError):
            validate_physical_name_no_sys("tenant-sys-vector-video")

    def test_sys_substring_allowed(self):
        """Names containing 'sys' as a substring (not a segment) should pass."""
        validate_physical_name_no_sys("system-keyword-index")
        validate_physical_name_no_sys("analysis-keyword-data")
        validate_physical_name_no_sys("my-syslog-index")
