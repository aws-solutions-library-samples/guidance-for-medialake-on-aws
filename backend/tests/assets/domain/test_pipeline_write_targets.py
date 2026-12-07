"""System-envelope confused-deputy guard (pure domain seam).

Save-time: a pipeline may only declare write targets its saving principal can
write. Execution-time: an envelope may only target a declared namespace.
"""

from __future__ import annotations

import pytest
from domain.pipeline_write_targets import (
    UndeclaredWriteTargetError,
    UngrantedWriteTargetError,
    assert_envelope_target_declared,
    validate_declared_write_targets,
)

from shared_utilities.metadata_grants import MetadataGrant


def _grant(namespaces):
    return [MetadataGrant(actions=["write"], namespaces=list(namespaces))]


# ---------------------------------------------------------------------------
# Save-time validation
# ---------------------------------------------------------------------------


def test_save_time_allows_declared_targets_within_grants():
    validate_declared_write_targets(
        ["dc", "ai-labels"],
        _grant(["dc", "ai-labels"]),
        grant_tenant_id="t1",
        resource_tenant_id="t1",
    )


def test_save_time_rejects_target_saver_cannot_write():
    with pytest.raises(UngrantedWriteTargetError):
        validate_declared_write_targets(
            ["dc", "restricted"],
            _grant(["dc"]),  # no grant for "restricted"
            grant_tenant_id="t1",
            resource_tenant_id="t1",
        )


def test_save_time_wildcard_grant_covers_any_target():
    validate_declared_write_targets(
        ["dc", "anything"],
        _grant(["*"]),
        grant_tenant_id="t1",
        resource_tenant_id="t1",
    )


# ---------------------------------------------------------------------------
# Execution-time enforcement
# ---------------------------------------------------------------------------


def test_execution_rejects_undeclared_namespace():
    with pytest.raises(UndeclaredWriteTargetError):
        assert_envelope_target_declared("secret", ["dc", "ai-labels"])


def test_execution_allows_declared_namespace():
    assert_envelope_target_declared("dc", ["dc", "ai-labels"])


def test_execution_none_declared_set_is_not_enforced():
    # Manual/legacy system write (no declared-target contract) is not blocked
    # here — the run-provenance trust boundary still governs it.
    assert_envelope_target_declared("dc", None)


def test_execution_empty_declared_set_rejects_any_target():
    with pytest.raises(UndeclaredWriteTargetError):
        assert_envelope_target_declared("dc", [])
