"""Waiting for the self-hosted models an import needs — pure Python, no AWS imports.

A job asks the Models Service for every model its plan needs before it creates anything
(``ensure_models``), creates its resources, and activates each one whose models are
ready. A resource whose models are still installing is held back: created and inactive.
The job then checks every :data:`CHECK_INTERVAL_SECONDS` with dry runs (``check_models``)
until each model is ready or has failed, and activates what it held back. A model that is
not ready after :data:`WAIT_LIMIT_SECONDS` has failed, and so has one whose answer waiting
cannot change (refused, no release in range, a broken installation, an upgrade or an
instance-backed install the importer may not make). A failed model fails the import and
leaves the resources that need it inactive (``TEMPLATE-037``).

This module turns Models Service answers into job state and decides, for one resource,
whether it may be activated. The job record keeps ``model_states``: ``model id ->``
``{state, action, version_range, required_by, version, installation_id, reason, detail,
asked_at, checked_at}``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "BLOCKING_PREVIEW_ACTIONS",
    "CHECK_INTERVAL_SECONDS",
    "FAILED",
    "MAX_MODELS_PER_CALL",
    "READY",
    "WAITING",
    "WAIT_LIMIT_SECONDS",
    "ModelGate",
    "any_waiting",
    "checked_states",
    "failed_models",
    "gate_for",
    "model_failure_message",
    "requested_states",
    "wanted_models",
]

#: How often a waiting job asks the Models Service again.
CHECK_INTERVAL_SECONDS = 30
#: How long a job waits for its models, from its first check.
WAIT_LIMIT_SECONDS = 60 * 60
#: Requirements the Models Service takes in one call.
MAX_MODELS_PER_CALL = 50

WAITING = "waiting"
READY = "ready"
FAILED = "failed"

#: Preview answers that refuse a submit: waiting cannot change them.
BLOCKING_PREVIEW_ACTIONS = frozenset({"admin_required", "unavailable", "waiting", "refused"})

#: A request's answer -> (state, failure reason).
_REQUESTED: dict[str, tuple[str, str | None]] = {
    "met": (READY, None),
    "install": (WAITING, None),
    "upgrade": (WAITING, None),
    "pending": (WAITING, None),
    "admin_required": (FAILED, "admin_required"),
    "unavailable": (FAILED, "unavailable"),
    "waiting": (FAILED, "needs_repair"),
    "refused": (FAILED, "refused"),
}

#: A check's (dry-run) answer -> (state, failure reason). A dry run that would install
#: means the installation went away while the job waited.
_CHECKED: dict[str, tuple[str, str | None]] = {
    "met": (READY, None),
    "pending": (WAITING, None),
    "install": (FAILED, "removed"),
    "upgrade": (FAILED, "out_of_range"),
    "admin_required": (FAILED, "out_of_range"),
    "unavailable": (FAILED, "unavailable"),
    "waiting": (FAILED, "needs_repair"),
    "refused": (FAILED, "refused"),
}

_REASON_TEXT = {
    "admin_required": "needs a platform administrator to install or upgrade it",
    "unavailable": "no shipped release satisfies the range",
    "needs_repair": "its installation needs repair by an operator",
    "refused": "the Models Service refused to place it",
    "removed": "its installation was removed while the import waited",
    "out_of_range": "the installed version moved outside the range while the import waited",
    "timed_out": "it was not ready within the wait limit",
    "unreachable": "the Models Service could not be reached",
}


def wanted_models(plan: Mapping[str, Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    """``(model id, range, required_by)`` for every model the frozen plan can ask for.

    A ``conflict`` row has no range to ask for; a submit refuses its plan, so it is
    skipped here rather than sent.
    """
    out: list[tuple[str, str, tuple[str, ...]]] = []
    for row in plan.get("model_requirements") or ():
        if not isinstance(row, Mapping) or row.get("status") == "conflict":
            continue
        model_id = str(row.get("model_id") or "")
        version_range = str(row.get("version_range") or "")
        if model_id and version_range:
            out.append((model_id, version_range, tuple(row.get("required_by") or ())))
    return sorted(set(out))


def _state(
    version_range: str,
    required_by: Sequence[str],
    outcome: Mapping[str, Any],
    table: Mapping[str, tuple[str, str | None]],
    *,
    base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    action = str(outcome.get("action") or "failed")
    state, reason = table.get(action, (FAILED, "unreachable"))
    row = dict(base or {})
    row.update(
        {
            "version_range": version_range,
            "required_by": list(required_by),
            "state": state,
            "action": action,
            "reason": reason,
        }
    )
    for key in ("version", "installation_id"):
        if outcome.get(key):
            row[key] = outcome[key]
    detail = outcome.get("detail") or outcome.get("error")
    row["detail"] = str(detail)[:300] if detail and state == FAILED else None
    return row


def requested_states(
    wanted: Iterable[tuple[str, str, Sequence[str]]],
    outcomes: Mapping[str, Mapping[str, Any]] | None,
    *,
    now: str,
) -> dict[str, dict[str, Any]]:
    """The model states after the job's request. ``outcomes`` is ``None`` when the
    Models Service could not be reached at all: every model has then failed."""
    states: dict[str, dict[str, Any]] = {}
    for model_id, version_range, required_by in wanted:
        outcome = (outcomes or {}).get(model_id) or {"action": "failed"}
        row = _state(version_range, required_by, outcome, _REQUESTED)
        row["asked_at"] = now
        row["checked_at"] = now
        states[model_id] = row
    return states


def checked_states(
    states: Mapping[str, Mapping[str, Any]],
    outcomes: Mapping[str, Mapping[str, Any]] | None,
    *,
    now: str,
    waited_seconds: float,
    limit_seconds: float = WAIT_LIMIT_SECONDS,
) -> dict[str, dict[str, Any]]:
    """The model states after one check of the models still waiting.

    ``outcomes`` is ``None`` when the check could not be made: a failed read is not a
    failed model, so the waiting ones stay waiting and only the limit ends the wait.
    """
    out: dict[str, dict[str, Any]] = {}
    for model_id, row in states.items():
        current = dict(row)
        if current.get("state") != WAITING:
            out[model_id] = current
            continue
        outcome = (outcomes or {}).get(model_id)
        if outcome is not None:
            current = _state(
                str(row.get("version_range") or ""),
                row.get("required_by") or (),
                outcome,
                _CHECKED,
                base=row,
            )
        if current.get("state") == WAITING and waited_seconds >= limit_seconds:
            current.update(state=FAILED, reason="timed_out", detail=None)
        current["checked_at"] = now
        out[model_id] = current
    return out


def any_waiting(states: Mapping[str, Mapping[str, Any]]) -> bool:
    return any(row.get("state") == WAITING for row in states.values())


def failed_models(states: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(m for m, row in states.items() if row.get("state") == FAILED)


@dataclass(frozen=True)
class ModelGate:
    """Whether one resource may be activated, given the models it needs."""

    waiting: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()

    @property
    def open(self) -> bool:
        return not self.waiting and not self.failed


def gate_for(models: Iterable[str], states: Mapping[str, Mapping[str, Any]]) -> ModelGate:
    """A resource's gate. A model the job holds no state for counts as ready: a plan
    from before model states existed, or one whose model was never asked for."""
    waiting: list[str] = []
    failed: list[str] = []
    for model_id in sorted(set(models)):
        state = (states.get(model_id) or {}).get("state", READY)
        if state == WAITING:
            waiting.append(model_id)
        elif state == FAILED:
            failed.append(model_id)
    return ModelGate(waiting=tuple(waiting), failed=tuple(failed))


def model_failure_message(models: Iterable[str], states: Mapping[str, Mapping[str, Any]]) -> str:
    """The ``TEMPLATE-037`` row message: which model, and why it did not become ready."""
    parts = []
    for model_id in sorted(set(models)):
        reason = (states.get(model_id) or {}).get("reason") or "unreachable"
        parts.append(f"{model_id}: {_REASON_TEXT.get(str(reason), str(reason))}")
    return "needs a self-hosted model that did not become ready (" + "; ".join(parts) + ")"
