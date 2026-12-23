"""A connector's provisioning run, as the record and the realtime frame describe it.

Creating a connector builds AWS resources and takes about 30 seconds, so ``POST
/connectors`` answers 202 with the record in status ``provisioning`` and the
provisioning worker does the work. The worker writes a ``provisioning`` block on the
record before each step and publishes a ``connector.provisioning`` frame. The record is
the truth; the frame is only a push, so a client that missed one reads the connector.

Stored (snake_case, under the record's ``provisioning`` attribute)::

    {state, step, total_steps, step_key, step_keys, started_at, updated_at, run_id, claimed_at, error}

Served (camelCase; ``run_id`` and ``claimed_at`` are the worker's lease and stay private)::

    {state, step, totalSteps, stepKey, startedAt, updatedAt, error?}

``step`` is 1-based: the step in progress while ``running``, the last one reached
otherwise. Step 1 is ``record`` (the settings saved; done when the 202 is sent), then the
steps of the shape's plan, then :data:`REGISTER`, :data:`CONNECTIVITY` and :data:`FINISH`.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

#: The record ``status`` of a connector whose infrastructure is being built. It accepts
#: no intake (``lifecycle_events.ingest_state_of``) and takes no operator command.
PROVISIONING_STATUS = "provisioning"

#: The record ``status`` of a connector of a ``setup`` type whose infrastructure is built
#: and whose customer has not yet deployed their side. It accepts no intake (intake state
#: ``paused``), and takes Check connection, edit and delete. A passing setup check makes
#: it ``active``.
AWAITING_SETUP_STATUS = "awaiting_setup"

#: ``provisioning.state`` values.
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"

#: Step keys that are not plan steps.
RECORD = "record"
REGISTER = "register"
CONNECTIVITY = "connectivity"
FINISH = "finish"
#: Steps after the resource plan: resources recorded for teardown, the connectivity
#: check, activation.
TRAILING_STEPS = (REGISTER, CONNECTIVITY, FINISH)

#: The frame type, and the tenant channel it is published on (the one the web app
#: already subscribes to for the queue gauges).
MESSAGE_TYPE = "connector.provisioning"

#: A run with no update for this long is dead (the worker's own limit is five minutes).
STALL_AFTER = timedelta(minutes=15)

#: ``error.code`` of a run that stopped updating.
STALLED_CODE = "PROVISIONING_STALLED"
STALLED_MESSAGE = (
    "Provisioning stopped making progress. Retry it, or delete this connector "
    "and contact an administrator if the problem persists."
)

#: Error ``message`` is shown to the user and kept short.
_MESSAGE_LIMIT = 400


def tenant_channel(tenant_id: str) -> str:
    """The tenant-broadcast realtime channel for connector updates."""
    return f"connectors:tenant:{tenant_id}"


def total_steps(plan_keys: Sequence[str]) -> int:
    """Every step of a run: ``record``, the plan's counted steps, the trailing three."""
    return 1 + len(plan_keys) + len(TRAILING_STEPS)


def step_keys_for(plan_keys: Sequence[str]) -> list[str]:
    """Every step key of a run, in order: ``record``, the plan's, the trailing three.
    ``step_keys[step - 1]`` is the key of step ``step``."""
    return [RECORD, *plan_keys, *TRAILING_STEPS]


def block(
    *,
    state: str,
    step: int,
    total: int,
    step_key: str,
    started_at: str,
    updated_at: str,
    run_id: str = "",
    claimed_at: str = "",
    error: Mapping[str, str] | None = None,
    step_keys: Sequence[str] = (),
) -> dict[str, Any]:
    """The ``provisioning`` attribute as stored."""
    stored: dict[str, Any] = {
        "state": state,
        "step": step,
        "total_steps": total,
        "step_key": step_key,
        "started_at": started_at,
        "updated_at": updated_at,
    }
    if step_keys:
        stored["step_keys"] = [str(k) for k in step_keys]
    if run_id:
        stored["run_id"] = run_id
    if claimed_at:
        stored["claimed_at"] = claimed_at
    if error:
        stored["error"] = {
            "code": str(error.get("code") or "PROVISIONING_FAILED"),
            "message": str(error.get("message") or "")[:_MESSAGE_LIMIT],
        }
    return stored


def initial_block(
    total: int,
    now: datetime,
    *,
    run_id: str,
    state: str = RUNNING,
    step_keys: Sequence[str] = (),
) -> dict[str, Any]:
    """The block the create route writes with the record: step 1, ``record``."""
    stamp = now.isoformat()
    return block(
        state=state,
        step=1,
        total=total,
        step_key=RECORD,
        started_at=stamp,
        updated_at=stamp,
        run_id=run_id,
        step_keys=step_keys,
    )


def of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The record's stored block, or ``{}``."""
    value = record.get("provisioning")
    return dict(value) if isinstance(value, Mapping) else {}


def wire(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """The block as the API serves it (camelCase), or ``None`` when the record has none."""
    stored = of(record)
    if not stored.get("state"):
        return None
    served: dict[str, Any] = {
        "state": stored["state"],
        "step": int(stored.get("step") or 0),
        "totalSteps": int(stored.get("total_steps") or 0),
        "stepKey": str(stored.get("step_key") or ""),
        "stepKeys": [str(k) for k in stored.get("step_keys") or []],
        "startedAt": stored.get("started_at") or "",
        "updatedAt": stored.get("updated_at") or "",
    }
    error = stored.get("error")
    if stored["state"] == FAILED and isinstance(error, Mapping):
        served["error"] = {
            "code": str(error.get("code") or ""),
            "message": str(error.get("message") or ""),
        }
    return served


def frame(connector_id: str, status: str, stored: Mapping[str, Any]) -> dict[str, Any]:
    """The ``connector.provisioning`` payload for a stored block."""
    served = wire({"provisioning": dict(stored)}) or {}
    return {
        "connectorId": connector_id,
        "status": status,
        **{k: v for k, v in served.items() if k not in ("startedAt",)},
    }


def is_provisioning(record: Mapping[str, Any]) -> bool:
    """Whether the connector's infrastructure is being built (status ``provisioning``)."""
    return record.get("status") == PROVISIONING_STATUS


def is_awaiting_setup(record: Mapping[str, Any]) -> bool:
    """Whether the connector is built and waits for the customer's setup to pass."""
    return record.get("status") == AWAITING_SETUP_STATUS


def is_running(record: Mapping[str, Any]) -> bool:
    return is_provisioning(record) and of(record).get("state") in (None, RUNNING)


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def is_stalled(record: Mapping[str, Any], now: datetime) -> bool:
    """A run (``running`` block, or status ``provisioning`` without a block) whose last
    update is :data:`STALL_AFTER` old. A deleted connector has no run."""
    if record.get("status") == "deleted":
        return False
    stored = of(record)
    state = stored.get("state")
    if state is None:
        if not is_provisioning(record):
            return False
    elif state != RUNNING:
        return False
    last = _parse(stored.get("updated_at") or record.get("updated_at") or record.get("created_at"))
    return last is not None and now - last >= STALL_AFTER


def stalled_updates(record: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """The record fields that mark a stalled run ``failed``."""
    stored = of(record)
    return {
        "status": "error",
        "status_message": STALLED_MESSAGE,
        "provisioning": block(
            state=FAILED,
            step=int(stored.get("step") or 1),
            total=int(stored.get("total_steps") or 0),
            step_key=str(stored.get("step_key") or RECORD),
            started_at=str(stored.get("started_at") or now.isoformat()),
            updated_at=now.isoformat(),
            run_id=str(stored.get("run_id") or ""),
            step_keys=stored.get("step_keys") or (),
            error={"code": STALLED_CODE, "message": STALLED_MESSAGE},
        ),
    }
