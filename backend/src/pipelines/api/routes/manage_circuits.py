"""Circuit breaker management routes.

GET /pipelines/circuits — list circuit breaker states
POST /pipelines/circuits/{id}/close — force-close a circuit

"""

from __future__ import annotations

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.services import CircuitBreaker

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
tracer = Tracer()

# In-memory circuit store (V1.1 stub — production uses DynamoDB)
_circuit_store: dict[str, CircuitBreaker] = {}


def register_circuit_routes(app: APIGatewayRestResolver) -> None:
    """Register circuit breaker management routes."""

    @app.get("/pipelines/circuits")
    @tracer.capture_method
    def list_circuits():
        """List all circuit breaker states."""
        get_current_context()
        circuits = [cb.to_dict() for cb in _circuit_store.values()]
        return json_response(data={"circuits": circuits})

    @app.post("/pipelines/circuits/<circuit_id>/close")
    @tracer.capture_method
    def close_circuit(circuit_id: str):
        """Force-close a circuit breaker (requires pipeline:circuits:manage)."""
        get_current_context()

        cb = _circuit_store.get(circuit_id)
        if cb is None:
            from shared_utilities.exceptions import NotFoundError

            raise NotFoundError(f"Circuit {circuit_id} not found")

        new_state = cb.force_close()
        logger.info(
            "Circuit force-closed",
            extra={
                "circuit_id": circuit_id,
                "new_state": new_state,
            },
        )

        return json_response(
            data={
                "circuit_id": circuit_id,
                "state": new_state,
            }
        )
