"""The refusal a command gets while a connector's infrastructure is being built."""

from __future__ import annotations

from typing import Any

from domain import provisioning as run_state
from shared_utilities import error_response


def refuse_while_provisioning(item: dict | None) -> Any:
    """The 409 ``CONNECTOR_PROVISIONING`` while the connector's status is ``provisioning``.

    ``None`` otherwise: a ``failed`` run leaves the status ``error``, and such a connector
    can be retried or deleted. The record is the truth, so this reads its ``status``.
    """
    if item is not None and run_state.is_provisioning(item):
        return error_response(
            409,
            "CONNECTOR_PROVISIONING",
            "This connector is still being provisioned. Wait for it to finish.",
        )
    return None
