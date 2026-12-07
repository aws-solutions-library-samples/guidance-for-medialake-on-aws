"""Unit tests for search index domain models."""

from indexes.domain.models import (
    VALID_STATUS_TRANSITIONS,
    IndexStatus,
    IndexType,
    Modality,
    ProvisioningMode,
    SimilarityMetric,
    StorageBackend,
)


class TestIndexStatusEnum:
    """Verify IndexStatus enum has all expected members."""

    def test_all_statuses_present(self):
        expected = {"pending", "creating", "active", "failed", "deactivated", "deleting", "deleted"}
        assert {s.value for s in IndexStatus} == expected


class TestIndexTypeEnum:
    """Verify IndexType enum values."""

    def test_keyword(self):
        assert IndexType.KEYWORD == "keyword"

    def test_vector(self):
        assert IndexType.VECTOR == "vector"


class TestStorageBackendEnum:
    """Verify StorageBackend enum values."""

    def test_opensearch(self):
        assert StorageBackend.OPENSEARCH == "opensearch"

    def test_s3_vector(self):
        assert StorageBackend.S3_VECTOR == "s3_vector"


class TestModalityEnum:
    """Verify Modality enum values."""

    def test_all_modalities(self):
        expected = {"video", "image", "audio", "text"}
        assert {m.value for m in Modality} == expected


class TestSimilarityMetricEnum:
    """Verify SimilarityMetric enum values."""

    def test_all_metrics(self):
        expected = {"l2", "cosine", "euclidean"}
        assert {m.value for m in SimilarityMetric} == expected


class TestProvisioningModeEnum:
    """Verify ProvisioningMode enum values."""

    def test_system(self):
        assert ProvisioningMode.SYSTEM == "system"

    def test_admin(self):
        assert ProvisioningMode.ADMIN == "admin"


class TestValidStatusTransitions:
    """Verify VALID_STATUS_TRANSITIONS covers the full state machine."""

    def test_every_status_has_entry(self):
        """Every IndexStatus must appear as a key in the transitions dict."""
        for status in IndexStatus:
            assert status in VALID_STATUS_TRANSITIONS, (
                f"{status} missing from VALID_STATUS_TRANSITIONS"
            )

    def test_pending_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.PENDING] == {IndexStatus.CREATING}

    def test_creating_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.CREATING] == {
            IndexStatus.ACTIVE,
            IndexStatus.FAILED,
        }

    def test_active_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.ACTIVE] == {
            IndexStatus.DEACTIVATED,
            IndexStatus.DELETING,
        }

    def test_failed_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.FAILED] == {IndexStatus.PENDING}

    def test_deactivated_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.DEACTIVATED] == {
            IndexStatus.ACTIVE,
            IndexStatus.DELETING,
        }

    def test_deleting_transitions(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.DELETING] == {IndexStatus.DELETED}

    def test_deleted_is_terminal(self):
        assert VALID_STATUS_TRANSITIONS[IndexStatus.DELETED] == set()

    def test_total_valid_transition_count(self):
        """Verify the exact number of valid transitions matches the state machine."""
        total = sum(len(targets) for targets in VALID_STATUS_TRANSITIONS.values())
        # pending→creating, creating→active, creating→failed, failed→pending,
        # active→deactivated, active→deleting, deactivated→active, deactivated→deleting,
        # deleting→deleted = 9 transitions
        assert total == 9
