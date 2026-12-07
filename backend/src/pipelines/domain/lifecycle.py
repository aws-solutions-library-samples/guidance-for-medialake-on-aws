"""Pipeline deployment lifecycle state machine.

Manages valid deployment status transitions following the deployment chain.
Provides validation for state transitions and querying valid next states.

"""

from __future__ import annotations

from domain.models import DeploymentStatus

__all__ = ["PipelineLifecycle"]


class PipelineLifecycle:
    """Pipeline deployment lifecycle state machine.

    Valid transitions follow the deployment chain:
        DRAFT → INITIALIZING → VALIDATING → CREATING_RESOURCES
        → PROCESSING_NODES → BUILDING_ASL → CREATING_STATE_MACHINE
        → CREATING_EVENT_RULES → FINALIZING → DEPLOYED

    Additional transitions:
        DEPLOYED → PAUSED, PAUSED → DEPLOYED  (activate/deactivate)
        any → DELETING                         (deletion always allowed)
        any → FAILED                           (failure always allowed)
    """

    # Deployment chain (ordered)
    _DEPLOYMENT_CHAIN: list[DeploymentStatus] = [
        DeploymentStatus.DRAFT,
        DeploymentStatus.INITIALIZING,
        DeploymentStatus.VALIDATING,
        DeploymentStatus.CREATING_RESOURCES,
        DeploymentStatus.PROCESSING_NODES,
        DeploymentStatus.BUILDING_ASL,
        DeploymentStatus.CREATING_STATE_MACHINE,
        DeploymentStatus.CREATING_EVENT_RULES,
        DeploymentStatus.FINALIZING,
        DeploymentStatus.DEPLOYED,
    ]

    # Explicit transition map
    _TRANSITIONS: dict[DeploymentStatus, set[DeploymentStatus]] = {}

    @classmethod
    def _build_transitions(cls) -> None:
        """Build the transition map from the deployment chain + special rules."""
        if cls._TRANSITIONS:
            return

        # Deployment chain: each status can transition to the next
        for i in range(len(cls._DEPLOYMENT_CHAIN) - 1):
            current = cls._DEPLOYMENT_CHAIN[i]
            next_status = cls._DEPLOYMENT_CHAIN[i + 1]
            cls._TRANSITIONS.setdefault(current, set()).add(next_status)

        # Activate / deactivate
        cls._TRANSITIONS.setdefault(DeploymentStatus.DEPLOYED, set()).add(DeploymentStatus.PAUSED)
        cls._TRANSITIONS.setdefault(DeploymentStatus.PAUSED, set()).add(DeploymentStatus.DEPLOYED)

        # Re-deploy from DEPLOYED (update triggers new deployment)
        cls._TRANSITIONS.setdefault(DeploymentStatus.DEPLOYED, set()).add(
            DeploymentStatus.INITIALIZING
        )

        # All statuses can transition to DELETING and FAILED
        for status in DeploymentStatus:
            cls._TRANSITIONS.setdefault(status, set()).add(DeploymentStatus.DELETING)
            cls._TRANSITIONS.setdefault(status, set()).add(DeploymentStatus.FAILED)

    @classmethod
    def validate_transition(
        cls, current_status: DeploymentStatus, target_status: DeploymentStatus
    ) -> bool:
        """Check if a transition from current_status to target_status is valid."""
        cls._build_transitions()
        valid_targets = cls._TRANSITIONS.get(current_status, set())
        return target_status in valid_targets

    @classmethod
    def get_valid_transitions(cls, current_status: DeploymentStatus) -> list[DeploymentStatus]:
        """Return the list of valid target statuses from the current status."""
        cls._build_transitions()
        return sorted(cls._TRANSITIONS.get(current_status, set()), key=lambda s: s.value)
