"""The schema lifecycle, driven by the frozen contract rather than re-encoded.

Lifecycle transitions are driven by ``lifecycle.json`` beside this module rather than
re-encoded in route code. The alternative is each route operation deciding for itself
which transitions are legal, which is how prose transition rules "get re-derived
differently by each implementer" — the sentence the contract opens with.

**One copy.** ``lifecycle.json`` here is the contract. ``contracts/schema/lifecycle.json``
is a symlink to it, so the contract suite and ``contracts/consumers.json`` watch the same
bytes this module reads. The file lives in ``domain/`` because the domain layer ships that
directory whole and ships nothing from ``contracts/``: a runtime read of the repository path
would raise ``FileNotFoundError`` in a deployed Lambda.

**What this module does not do.** It answers "is this transition legal, and what does the
contract say about it" — nothing else. Preconditions are returned as the contract's own
**labels**, not evaluated: "every referenced fieldId exists and is readable in this tenant"
needs a repository, and a domain module that quietly evaluated half its preconditions and
silently skipped the other half would be worse than one that evaluates none — the caller
could not tell which half it got. :func:`preconditions_for` hands them back so a route can
satisfy each one explicitly.

**Majors start at 1.** A version is ``draft`` until someone publishes it, and publishing is
the act of committing to a contract others may pin, so a ``0.x`` line would encode the same
signal a second time. ``FIRST_MAJOR`` is the lowest pinnable major.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = [
    "FIRST_MAJOR",
    "LIFECYCLE_BLOCK",
    "LIFECYCLE_BLOCK_VERSION",
    "LifecycleTransition",
    "UnknownLifecycleError",
    "accepts_writes",
    "assert_transition_legal",
    "initial_state",
    "is_mutable",
    "is_pinnable",
    "is_resolvable",
    "is_terminal",
    "legal_targets",
    "lifecycle_names",
    "load_lifecycle_contract",
    "preconditions_for",
    "state_names",
    "transition_for_action",
    "transitions_from",
]

#: The two lifecycles the contract defines. Named constants rather than bare strings so a
#: typo is an ``ImportError`` at module load instead of an ``UnknownLifecycleError`` on the
#: one request that exercises the branch.
LIFECYCLE_BLOCK_VERSION = "blockVersion"
LIFECYCLE_BLOCK = "block"

_CONTRACT_PATH = Path(__file__).with_name("lifecycle.json")

#: The MAJOR every block line starts on, and the lowest one that can be pinned.
FIRST_MAJOR = 1

#: ``acceptsWrites`` is ``True``, ``False``, or a STRING naming the condition under which
#: writes are accepted. The string must survive translation: collapsing
#: ``"existing-assignments-only"`` to ``True`` would say a deprecated major accepts new
#: assignments.
_WRITE_GATE_EXISTING_ONLY = "existing-assignments-only"


class UnknownLifecycleError(KeyError):
    """A lifecycle or state the contract does not define.

    A ``KeyError`` subclass rather than a validation error: reaching here means *code*
    asked about something the frozen contract has no entry for, which is a programming
    mistake, not a caller's bad input. Answering "not legal" instead would let a typo'd
    state name read as a legitimate refusal.
    """


@dataclass(frozen=True)
class LifecycleTransition:
    """One row of the contract's transition table, as the contract states it."""

    lifecycle: str
    source: str
    target: str
    action: str
    route: str
    permission: str
    http_success: int
    preconditions: tuple[str, ...]
    emits: tuple[str, ...]
    atomic_write: str = ""
    notes: str = ""

    @property
    def is_atomic(self) -> bool:
        """Whether the contract requires a single atomic write for this transition.

        Read from the presence of ``atomicWrite``, which every transition in the contract
        carries. It matters at the route: publish sets the status, writes the resolved
        field snapshot, computes the content hash and freezes the referenced fields — four
        writes that are one fact, and a partial application leaves a major that claims to
        be published with nothing pinned.
        """
        return bool(self.atomic_write)


@lru_cache(maxsize=1)
def load_lifecycle_contract() -> dict[str, Any]:
    """The vendored contract, parsed once.

    Cached because a Lambda container serves many requests and this file does not change
    within one; and because an uncached read makes every legality check a disk hit.
    """
    return json.loads(_CONTRACT_PATH.read_text(encoding="utf-8"))


def lifecycle_names() -> tuple[str, ...]:
    """Every lifecycle the contract defines, in declaration order."""
    return tuple(load_lifecycle_contract()["lifecycles"])


def _lifecycle(name: str) -> dict[str, Any]:
    lifecycles = load_lifecycle_contract()["lifecycles"]
    try:
        return lifecycles[name]
    except KeyError:
        raise UnknownLifecycleError(
            f"No lifecycle {name!r} in the frozen contract; it defines {sorted(lifecycles)}."
        ) from None


def state_names(lifecycle: str) -> tuple[str, ...]:
    """Every state of a lifecycle, in the contract's declaration order.

    Order is preserved rather than sorted: the contract lists states in lifecycle order
    (``draft`` → ``active`` → ``deprecated`` → ``archived``), which is how a UI should
    render them and how a reader expects to see them.
    """
    return tuple(_lifecycle(lifecycle)["states"])


def initial_state(lifecycle: str) -> str:
    """The state a new record starts in.

    Not the same for both lifecycles, which is the point of asking rather than assuming: a
    ``BlockVersion`` starts ``draft``, but a ``Block`` starts **active** — a block is not a
    contract, it is a container, so there is nothing about it to publish.
    """
    return _lifecycle(lifecycle)["initial"]


def is_terminal(lifecycle: str, state: str) -> bool:
    """Whether a state has no outward transitions."""
    _assert_state(lifecycle, state)
    return state in _lifecycle(lifecycle)["terminal"]


def _assert_state(lifecycle: str, state: str) -> None:
    states = _lifecycle(lifecycle)["states"]
    if state not in states:
        raise UnknownLifecycleError(
            f"{lifecycle!r} has no state {state!r}; the contract defines {sorted(states)}."
        )


def _flag(lifecycle: str, state: str, flag: str) -> Any:
    _assert_state(lifecycle, state)
    return _lifecycle(lifecycle)["states"][state][flag]


def is_mutable(lifecycle: str, state: str) -> bool:
    """Whether a record in this state may still be edited."""
    return bool(_flag(lifecycle, state, "mutable"))


def is_pinnable(lifecycle: str, state: str) -> bool:
    """Whether new records may bind to this state.

    ``pinnable`` and ``resolvable`` are **different** flags and both matter: ``deprecated``
    is resolvable but NOT pinnable, which is precisely what makes deprecation different
    from archival — existing records keep validating while new bindings are refused.
    Collapsing the two would either break every record on a deprecated major or let new
    records land on one.
    """
    return bool(_flag(lifecycle, state, "pinnable"))


def is_resolvable(lifecycle: str, state: str) -> bool:
    """Whether a record bound to this state still resolves."""
    return bool(_flag(lifecycle, state, "resolvable"))


def accepts_writes(lifecycle: str, state: str) -> bool | str:
    """``True``, ``False``, or the contract's own string naming the gate.

    Returns the raw contract value rather than a boolean, deliberately. ``deprecated``
    carries ``"existing-assignments-only"``: reducing that to ``True`` would tell a caller
    a deprecated major accepts new assignments. Returning the string forces a caller to
    handle the gate or fail to type-check.
    """
    value = _flag(lifecycle, state, "acceptsWrites")
    if value is True or value is False or value == _WRITE_GATE_EXISTING_ONLY:
        return value
    raise UnknownLifecycleError(
        f"{lifecycle}.{state}.acceptsWrites is {value!r}, which this module does not "
        "recognise. A new write gate is a decision that needs handling at every call "
        "site, so it fails here rather than being coerced to a boolean."
    )


def _transitions(lifecycle: str) -> list[LifecycleTransition]:
    return [
        LifecycleTransition(
            lifecycle=lifecycle,
            source=row["from"],
            target=row["to"],
            action=row["action"],
            route=row["route"],
            permission=row["permission"],
            http_success=int(row["httpSuccess"]),
            preconditions=tuple(row.get("preconditions", ())),
            emits=tuple(row.get("emits", ())),
            atomic_write=row.get("atomicWrite", ""),
            notes=row.get("notes", ""),
        )
        for row in _lifecycle(lifecycle).get("transitions", [])
    ]


def transitions_from(lifecycle: str, state: str) -> tuple[LifecycleTransition, ...]:
    """Every legal transition out of a state."""
    _assert_state(lifecycle, state)
    return tuple(t for t in _transitions(lifecycle) if t.source == state)


def legal_targets(lifecycle: str, state: str) -> tuple[str, ...]:
    """The states reachable from here — what a 409/422 response should list.

    ``SCHEMA-059``'s response carries ``currentStatus`` and the legal transitions from it,
    and this is where that list comes from. A refusal that does not say what *is* legal
    makes the caller guess, and a guessing caller retries.
    """
    return tuple(t.target for t in transitions_from(lifecycle, state))


def transition_for_action(lifecycle: str, action: str) -> LifecycleTransition:
    """The transition an action names.

    Actions are the contract's stable handle — ``publish``, ``deprecate``,
    ``deprecateBlock`` — and they are what a route is *for*. Note the block lifecycle names
    its actions ``deprecateBlock`` / ``archiveBlock`` rather than reusing ``deprecate`` /
    ``archive``: both lifecycles are reachable from one service, and one name meaning two
    transitions is the ambiguity this lookup would otherwise inherit.
    """
    for transition in _transitions(lifecycle):
        if transition.action == action:
            return transition
    raise UnknownLifecycleError(
        f"{lifecycle!r} has no action {action!r}; it defines "
        f"{sorted(t.action for t in _transitions(lifecycle))}."
    )


def preconditions_for(lifecycle: str, action: str) -> tuple[str, ...]:
    """The contract's precondition **labels** for an action — not an evaluation.

    Handed back as text on purpose. "every referenced fieldId exists and is readable in
    this tenant" needs a repository and a tenant context; "status == draft" does not. A
    function that evaluated the cheap ones and silently skipped the rest would give a
    caller no way to know which half it got, and the expensive ones are the ones that
    matter — archiving out from under live records leaves instances validating against a
    major that can no longer be resolved.
    """
    return transition_for_action(lifecycle, action).preconditions


def assert_transition_legal(lifecycle: str, current: str, target: str) -> LifecycleTransition:
    """Refuse an illegal transition, and return the contract row for a legal one.

    Returns the row rather than ``None`` so the caller gets the success status, the
    permission, the events to emit and the preconditions to satisfy from the same lookup
    that authorised the move. Two lookups is how a route ends up emitting the right event
    with the wrong status code.

    Raises:
        IllegalTransitionError: ``SCHEMA-059``. The message names the current state and
            the legal targets, which is what the contract says the response carries.
        UnknownLifecycleError: the lifecycle or either state is not in the contract.
    """
    _assert_state(lifecycle, current)
    _assert_state(lifecycle, target)

    for transition in transitions_from(lifecycle, current):
        if transition.target == target:
            return transition

    from domain.errors import IllegalTransitionError

    targets = legal_targets(lifecycle, current)
    legal = ", ".join(targets) if targets else "nothing — this state is terminal"
    raise IllegalTransitionError(
        f"{lifecycle} cannot go {current!r} -> {target!r}. From {current!r} the legal "
        f"transitions are: {legal} (SCHEMA-059)."
    )
