"""Domain state-machine coverage for the tenant lifecycle validator.

Pure-Python domain tests (no AWS): they lock the FULL transition matrix of
``validate_tenant_status_transition`` / ``VALID_STATUS_TRANSITIONS``, including
the ``suspended`` and ``deleted`` edges, so the state machine stays authoritative
independently of the routes that use it.

The route-boundary behaviour (deactivate/reactivate) is covered by
``test_lifecycle_routes.py``; this file guards the state machine itself so the
enum states stay authoritative.
"""

from __future__ import annotations

import itertools

import pytest
from domain.models import TenantStatus
from domain.validation import VALID_STATUS_TRANSITIONS, validate_tenant_status_transition

# The authoritative matrix (validation.py:7-12). Every (from, to)
# pair in the enum is enumerated below; anything NOT listed here must be rejected.
_ALLOWED_EDGES = {
    (TenantStatus.PROVISIONING, TenantStatus.ACTIVE),
    (TenantStatus.PROVISIONING, TenantStatus.INACTIVE),
    (TenantStatus.ACTIVE, TenantStatus.INACTIVE),
    (TenantStatus.ACTIVE, TenantStatus.SUSPENDED),
    (TenantStatus.ACTIVE, TenantStatus.DELETED),
    (TenantStatus.INACTIVE, TenantStatus.ACTIVE),
    (TenantStatus.INACTIVE, TenantStatus.DELETED),
    (TenantStatus.SUSPENDED, TenantStatus.ACTIVE),
    (TenantStatus.SUSPENDED, TenantStatus.DELETED),
}


class TestTransitionMatrixExhaustive:
    """Every ordered pair of states resolves to exactly the pinned matrix."""

    @pytest.mark.parametrize(
        "current,target",
        list(itertools.product(TenantStatus, TenantStatus)),
    )
    def test_edge_matches_pinned_matrix(self, current, target):
        expected = (current, target) in _ALLOWED_EDGES
        assert validate_tenant_status_transition(current, target) is expected, (
            f"{current} -> {target} expected allowed={expected}"
        )


class TestSuspendedEdgesReachable:
    """The suspend edges stay reachable: active → suspended, suspended → active and suspended → deleted."""

    def test_active_to_suspended_allowed(self):
        assert validate_tenant_status_transition(TenantStatus.ACTIVE, TenantStatus.SUSPENDED)

    def test_suspended_to_active_allowed(self):
        assert validate_tenant_status_transition(TenantStatus.SUSPENDED, TenantStatus.ACTIVE)

    def test_suspended_to_deleted_allowed(self):
        assert validate_tenant_status_transition(TenantStatus.SUSPENDED, TenantStatus.DELETED)

    def test_inactive_to_suspended_rejected(self):
        # Only an active tenant may be suspended — inactive has no suspend edge.
        assert not validate_tenant_status_transition(TenantStatus.INACTIVE, TenantStatus.SUSPENDED)


class TestDeletedIsTerminal:
    """``deleted`` is a sink: no outgoing edge, so no resurrection is possible."""

    def test_deleted_has_no_outgoing_edges(self):
        assert VALID_STATUS_TRANSITIONS[TenantStatus.DELETED] == []

    @pytest.mark.parametrize("target", list(TenantStatus))
    def test_deleted_to_anything_rejected(self, target):
        assert not validate_tenant_status_transition(TenantStatus.DELETED, target)


class TestNoSelfTransitions:
    """A redundant same-state transition is never valid (drives the route 409s)."""

    @pytest.mark.parametrize("state", list(TenantStatus))
    def test_self_edge_rejected(self, state):
        assert not validate_tenant_status_transition(state, state)
