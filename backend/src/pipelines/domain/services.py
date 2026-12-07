"""Pipeline domain services — pure Python, no AWS imports.

Pipeline lifecycle state machine with valid state transitions.

"""

from __future__ import annotations

from domain.models import DeploymentStatus, ExecutionStatus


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


class VersionDiffEngine:
    """Computes diffs between two pipeline version snapshots.

    Each side is read through :func:`domain.version_graph.graph_of`, which accepts a
    deploy row (``{"configuration": …, "compiler_manifest": …}``), a save row
    (``{"configuration": …}``) and a bare configuration, then projected to its
    :func:`domain.projections.definition`: a node is ``modified`` when its parameters,
    version or behavioural step settings changed, never because it moved, was renamed,
    got a note or a pin, or changed lineage. A side that holds no graph (an audit row, a
    version 1 that create never wrote) is reported as ``{"graph": "not_recorded"}``
    rather than as an empty graph, so compare never lists every node as added.
    """

    @staticmethod
    def compare_versions(
        old_snapshot: dict,
        new_snapshot: dict,
    ) -> dict:
        """Compare two version snapshots and return a structured diff.

        Returns:
            Dict with added/removed/modified keys for nodes and edges and the changed
            settings, or ``{"graph": "not_recorded", "side": "old"|"new"|"both"}``.
        """
        from domain import projections  # noqa: PLC0415
        from domain.version_graph import graph_of  # noqa: PLC0415

        old_graph = graph_of(old_snapshot)
        new_graph = graph_of(new_snapshot)
        if old_graph is None or new_graph is None:
            side = (
                "both"
                if old_graph is None and new_graph is None
                else ("old" if old_graph is None else "new")
            )
            return {"graph": "not_recorded", "side": side}
        old_def = projections.definition(old_graph)
        new_def = projections.definition(new_graph)

        diff: dict = {
            "nodes": {"added": [], "removed": [], "modified": []},
            "edges": {"added": [], "removed": [], "modified": []},
            "settings": {"changed": {}},
        }

        def key(n: dict) -> str:
            return n.get("instance_id", n.get("instanceId", ""))

        old_nodes = {key(n): n for n in old_def.get("nodes", [])}
        new_nodes = {key(n): n for n in new_def.get("nodes", [])}

        for nid in new_nodes:
            if nid not in old_nodes:
                diff["nodes"]["added"].append(nid)
            elif new_nodes[nid] != old_nodes[nid]:
                diff["nodes"]["modified"].append(nid)
        for nid in old_nodes:
            if nid not in new_nodes:
                diff["nodes"]["removed"].append(nid)

        old_edges = {e.get("id", ""): e for e in old_def.get("edges", [])}
        new_edges = {e.get("id", ""): e for e in new_def.get("edges", [])}

        for eid in new_edges:
            if eid not in old_edges:
                diff["edges"]["added"].append(eid)
            elif new_edges[eid] != old_edges[eid]:
                diff["edges"]["modified"].append(eid)
        for eid in old_edges:
            if eid not in new_edges:
                diff["edges"]["removed"].append(eid)

        old_settings = old_def.get("settings") or {}
        new_settings = new_def.get("settings") or {}
        for setting in set(old_settings) | set(new_settings):
            if old_settings.get(setting) != new_settings.get(setting):
                diff["settings"]["changed"][setting] = {
                    "old": old_settings.get(setting),
                    "new": new_settings.get(setting),
                }

        return diff


# ---------------------------------------------------------------------------
# Circuit Breaker (V1.1)
# ---------------------------------------------------------------------------


class CircuitBreakerState:
    """Circuit breaker states."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """Circuit breaker state machine for pipeline step resilience.

    Transitions:
        CLOSED → OPEN when failure_count >= threshold
        OPEN → HALF_OPEN after cooldown_seconds elapsed
        HALF_OPEN → CLOSED on success
        HALF_OPEN → OPEN on failure (with backoff multiplier)

    Each circuit is scoped to (environment, node_type, step_id).
    """

    def __init__(
        self,
        environment: str,
        node_type: str,
        step_id: str,
        threshold: int = 5,
        cooldown_seconds: int = 60,
        backoff_multiplier: float = 2.0,
        max_backoff_multiplier: float = 16.0,
    ) -> None:
        self.environment = environment
        self.node_type = node_type
        self.step_id = step_id
        self.threshold = max(1, threshold)
        self.cooldown_seconds = max(1, cooldown_seconds)
        self.backoff_multiplier = max(1.0, backoff_multiplier)
        self.max_backoff_multiplier = max_backoff_multiplier

        self.state: str = CircuitBreakerState.CLOSED
        self.failure_count: int = 0
        self.last_failure_time: float = 0.0
        self.current_cooldown: float = float(self.cooldown_seconds)

    @property
    def circuit_key(self) -> str:
        """DynamoDB PK for this circuit."""
        return f"CIRCUIT#{self.environment}#{self.node_type}#{self.step_id}"

    def record_failure(self, timestamp: float) -> str:
        """Record a failure and potentially trip the circuit.

        Returns the new state after recording.
        """
        self.failure_count += 1
        self.last_failure_time = timestamp

        if self.state == CircuitBreakerState.CLOSED:
            if self.failure_count >= self.threshold:
                self.state = CircuitBreakerState.OPEN
                self.current_cooldown = float(self.cooldown_seconds)
        elif self.state == CircuitBreakerState.HALF_OPEN:
            self.state = CircuitBreakerState.OPEN
            self.current_cooldown = min(
                self.current_cooldown * self.backoff_multiplier,
                self.cooldown_seconds * self.max_backoff_multiplier,
            )

        return self.state

    def record_success(self) -> str:
        """Record a success. Resets circuit if in HALF_OPEN.

        Returns the new state after recording.
        """
        if self.state == CircuitBreakerState.HALF_OPEN:
            self.state = CircuitBreakerState.CLOSED
            self.failure_count = 0
            self.current_cooldown = float(self.cooldown_seconds)
        return self.state

    def should_allow_request(self, current_time: float) -> bool:
        """Check if a request should be allowed through the circuit."""
        if self.state == CircuitBreakerState.CLOSED:
            return True
        if self.state == CircuitBreakerState.OPEN:
            elapsed = current_time - self.last_failure_time
            if elapsed >= self.current_cooldown:
                self.state = CircuitBreakerState.HALF_OPEN
                return True
            return False
        # HALF_OPEN: allow one probe request
        return True

    def force_close(self) -> str:
        """Manually close the circuit (admin action)."""
        self.state = CircuitBreakerState.CLOSED
        self.failure_count = 0
        self.current_cooldown = float(self.cooldown_seconds)
        return self.state

    def to_dict(self) -> dict:
        """Serialize circuit state for storage."""
        return {
            "environment": self.environment,
            "node_type": self.node_type,
            "step_id": self.step_id,
            "state": self.state,
            "failure_count": self.failure_count,
            "last_failure_time": self.last_failure_time,
            "current_cooldown": self.current_cooldown,
            "threshold": self.threshold,
            "cooldown_seconds": self.cooldown_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict) -> CircuitBreaker:
        """Deserialize circuit state from storage."""
        cb = cls(
            environment=data["environment"],
            node_type=data["node_type"],
            step_id=data["step_id"],
            threshold=data.get("threshold", 5),
            cooldown_seconds=data.get("cooldown_seconds", 60),
        )
        cb.state = data.get("state", CircuitBreakerState.CLOSED)
        cb.failure_count = data.get("failure_count", 0)
        cb.last_failure_time = data.get("last_failure_time", 0.0)
        cb.current_cooldown = data.get("current_cooldown", float(cb.cooldown_seconds))
        return cb


def compute_pipeline_health_score(
    recent_executions: list[dict],
    dlq_depth: int = 0,
) -> int:
    """Compute a health score (0–100) for a pipeline.

    Scoring formula:
    - Base score: 100
    - Deduct points for failed executions (up to -60)
    - Deduct points for DLQ depth (up to -30)
    - Deduct points for timed-out executions (up to -10)

    Args:
        recent_executions: List of recent execution dicts with 'status' key.
        dlq_depth: Number of messages in the pipeline's DLQ.

    Returns:
        Integer health score clamped to 0–100.
    """
    if not recent_executions:
        # No executions yet — healthy by default
        return 100 if dlq_depth == 0 else max(0, 100 - min(dlq_depth * 10, 30))

    total = len(recent_executions)
    failed = sum(
        1
        for e in recent_executions
        if e.get("status") in (ExecutionStatus.FAILED, ExecutionStatus.FAILED.value, "failed")
    )
    timed_out = sum(
        1
        for e in recent_executions
        if e.get("status")
        in (ExecutionStatus.TIMED_OUT, ExecutionStatus.TIMED_OUT.value, "timed_out")
    )

    score = 100

    # Failure penalty: up to 60 points
    if total > 0:
        failure_rate = failed / total
        score -= int(failure_rate * 60)

    # Timeout penalty: up to 10 points
    if total > 0:
        timeout_rate = timed_out / total
        score -= int(timeout_rate * 10)

    # DLQ penalty: up to 30 points
    dlq_penalty = min(dlq_depth * 10, 30)
    score -= dlq_penalty

    return max(0, min(100, score))
