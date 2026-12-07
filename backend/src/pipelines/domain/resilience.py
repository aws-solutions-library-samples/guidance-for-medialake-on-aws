"""Pipeline resilience patterns — circuit breaker and health scoring.

Provides circuit breaker state machine for pipeline step resilience and
health score computation based on recent execution history.

 (V1.1)**
"""

from __future__ import annotations

from domain.models import ExecutionStatus

__all__ = [
    "CircuitBreakerState",
    "CircuitBreaker",
    "compute_pipeline_health_score",
]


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
