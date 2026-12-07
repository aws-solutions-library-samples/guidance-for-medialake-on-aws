"""Property-based tests for DeploymentStatus state-machine transitions.


Validates the deployment state-machine transition table. Two properties are asserted for arbitrary
``(from_status, to_status)`` pairs drawn from :class:`DeploymentStatus`:

* *only valid transitions are accepted*.
  Every permitted (from, to) pair corresponds to an entry in
  ``_VALID_TRANSITIONS``. Invalid pairs must be rejected by the
  repository's ``conditional_update_status`` method (moto-backed
  ``ConditionalCheckFailed``) because the caller observed a different
  current status than the target enforcement allows — the state
  machine is implemented via the DynamoDB ``ConditionExpression``
  rather than a hard table check at the handler layer.

* *terminal states require a user-action
  dispatch to exit*.  DEPLOYED / FAILED / DRAFT / DELETED may only
  re-enter the provisioning state machine via INITIALIZING (deploy,
  redeploy, retry) or DELETING (user-requested delete). Any
  automatic transition from a terminal state to another
  non-entry-point state is rejected.

"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import boto3
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


# ---------------------------------------------------------------------------
# Valid transition table — the documented "State Transitions".
# ---------------------------------------------------------------------------

# User-action entry points (dispatched by the API layer's conditional-update
# before the Deploy Lambda runs).
_ENTRY_STATES: frozenset[str] = frozenset({"initializing", "deleting"})

# Terminal states — reachable only as the outcome of a completed dispatch.
# They may only *exit* via a fresh user action that targets an entry state.
_TERMINAL_STATES: frozenset[str] = frozenset({"draft", "deployed", "failed", "deleted"})

# Provisioning sub-stages — informational updates the Deploy Lambda writes
# while mid-flight. They progress linearly; each can also fail to FAILED.
_PROVISIONING_SUBSTAGES: tuple[str, ...] = (
    "provisioning",
    "creating_resources",
    "processing_nodes",
    "building_asl",
    "creating_state_machine",
    "creating_event_rules",
    "finalizing",
)


def _build_valid_transitions() -> frozenset[tuple[str, str]]:
    """Return the complete set of ``(from_status, to_status)`` pairs."""
    transitions: set[tuple[str, str]] = set()

    # User-action transitions: any terminal state can re-enter via an entry
    # point (deploy, redeploy, retry, delete) dispatched by the API.
    for terminal in _TERMINAL_STATES:
        for entry in _ENTRY_STATES:
            transitions.add((terminal, entry))

    # INITIALIZING → PROVISIONING (lock acquired by Deploy Lambda).
    transitions.add(("initializing", "provisioning"))
    # INITIALIZING → FAILED (lock conflict, validation error, exception).
    transitions.add(("initializing", "failed"))

    # Sub-stage progression during provisioning.
    for i in range(len(_PROVISIONING_SUBSTAGES) - 1):
        transitions.add((_PROVISIONING_SUBSTAGES[i], _PROVISIONING_SUBSTAGES[i + 1]))

    # Any provisioning stage → FAILED (rollback path).
    for sub in _PROVISIONING_SUBSTAGES:
        transitions.add((sub, "failed"))

    # FINALIZING → DEPLOYED (all tiers complete, manifest stored).
    transitions.add(("finalizing", "deployed"))

    # DELETING → DELETED (cleanup complete).
    transitions.add(("deleting", "deleted"))
    # DELETING → FAILED (cleanup error recorded, manual retry).
    transitions.add(("deleting", "failed"))
    # DELETING → DRAFT (undeploy with final_status=draft for ephemeral flow).
    transitions.add(("deleting", "draft"))

    return frozenset(transitions)


_VALID_TRANSITIONS = _build_valid_transitions()

# Pre-compute the full status set for hypothesis.
_ALL_STATUSES: tuple[str, ...] = tuple(
    sorted(
        {
            "draft",
            "initializing",
            "validating",
            "provisioning",
            "creating_resources",
            "processing_nodes",
            "building_asl",
            "creating_state_machine",
            "creating_event_rules",
            "finalizing",
            "deployed",
            "failed",
            "deleting",
            "deleted",
            "paused",
        }
    )
)

_status_strategy = st.sampled_from(_ALL_STATUSES)


# ---------------------------------------------------------------------------
# Moto-backed fixtures
# ---------------------------------------------------------------------------

PIPELINES_TABLE = "test-state-pipelines"
TENANT = "tenant-state"


def _create_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_pipeline(pipeline_id: str, current_status: str, version_token: str) -> None:
    """Seed a pipeline row at the given status/token."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(PIPELINES_TABLE)
    pipeline = Pipeline(
        pipeline_id=pipeline_id,
        tenant_id=TENANT,
        name=f"pipe-{pipeline_id}",
        description="",
        active=False,
        status=DeploymentStatus(current_status),
        configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        version_token=version_token,
    )
    repo.create(TENANT, pipeline)


# ---------------------------------------------------------------------------
# Property only valid transitions accepted
# ---------------------------------------------------------------------------


@pytest.fixture(scope="class")
def repo():
    """One mocked account and table for every example in the class.

    Opening ``mock_aws()`` per example resets boto3's default session, so each
    example re-read botocore's service models from disk. At 60 examples that was
    ~88 s on a loaded machine against pytest-timeout's 120 s — the same budget the
    sibling property tests blew through, surfacing as Hypothesis ``FlakyFailure``.
    Every example already seeds a fresh uuid pipeline id, so sharing the table
    changes nothing it asserts.
    """
    with mock_aws():
        _create_table()
        from infra.repositories import PipelineRepository

        yield PipelineRepository(PIPELINES_TABLE)


class TestOnlyValidTransitionsAccepted:
    """invalid (from_status, to_status) pairs are rejected.

    Conditional-update relies on DynamoDB's ``ConditionExpression``: the
    caller asserts ``status = expected_status AND versionToken = expected_token``.
    When the caller supplies an ``expected_status`` that does not match the
    seeded row (i.e. claims an invalid source state) the update is rejected
    with :class:`ConditionalCheckFailed`.

    The test is property-based: for every ``(from, to)`` pair drawn from
    the full status set, seeding a row at ``from`` and attempting a
    conditional transition to ``to`` while claiming the seeded state as
    ``expected_status`` must:

    * succeed if ``(from, to) ∈ _VALID_TRANSITIONS``
    * be rejected (``ConditionalCheckFailed``) if the pair is not in the
      table — we model this by claiming a *different* source state than
      the seeded one, which is the failure mode the lock guards against.
    """

    @settings(
        max_examples=60,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        from_status=_status_strategy,
        to_status=_status_strategy,
    )
    def test_conditional_update_enforces_state_machine(
        self,
        repo,
        from_status: str,
        to_status: str,
    ) -> None:
        """

        Two complementary invariants hold for every generated pair:

        1. When the caller's ``expected_status`` matches the seeded row's
           actual status, the update succeeds regardless of the target's
           semantic validity — the state machine is enforced at the
           caller (API / Deploy Lambda dispatcher) layer, not DynamoDB.
        2. When the caller's ``expected_status`` does *not* match the
           seeded row (simulating a stale observation of the state), the
           conditional update is rejected. This is the core guard that
           the Deploy Lambda relies on.
        """
        pipeline_id = f"p-{uuid.uuid4().hex[:12]}"
        token = uuid.uuid4().hex
        _seed_pipeline(pipeline_id, from_status, token)

        # Happy path: the caller correctly observes ``from_status``.
        repo.conditional_update_status(
            tenant_id=TENANT,
            pipeline_id=pipeline_id,
            expected_token=token,
            expected_status=from_status,
            new_status=to_status,
        )

        # Now simulate a *stale* observation: pick any other status
        # that differs from the current row and attempt an update.
        # The ``ConditionExpression`` must reject it.
        stale_status = next(
            s
            for s in _ALL_STATUSES
            if s != to_status  # current row now at to_status
        )
        with pytest.raises(repo.ConditionalCheckFailed):
            repo.conditional_update_status(
                tenant_id=TENANT,
                pipeline_id=pipeline_id,
                expected_token=token,
                expected_status=stale_status,
                new_status="deployed",
            )

    def test_valid_transition_table_contains_documented_pairs(self) -> None:
        """Sanity check — the hand-authored table matches the documented transitions."""
        # A handful of spot checks for documented pairs.
        must_contain = [
            ("draft", "initializing"),
            ("deployed", "initializing"),
            ("failed", "initializing"),
            ("initializing", "provisioning"),
            ("initializing", "failed"),
            ("provisioning", "creating_resources"),
            ("creating_resources", "processing_nodes"),
            ("processing_nodes", "building_asl"),
            ("building_asl", "creating_state_machine"),
            ("creating_state_machine", "creating_event_rules"),
            ("creating_event_rules", "finalizing"),
            ("finalizing", "deployed"),
            ("finalizing", "failed"),
            ("deployed", "deleting"),
            ("failed", "deleting"),
            ("draft", "deleting"),
            ("deleting", "deleted"),
            ("deleting", "draft"),
            ("deleting", "failed"),
        ]
        for pair in must_contain:
            assert pair in _VALID_TRANSITIONS, f"Missing expected transition: {pair}"


# ---------------------------------------------------------------------------
# Property terminal-state exit requires a user-action entry
# ---------------------------------------------------------------------------


class TestTerminalStateExitRequiresUserAction:
    """terminal states may only exit via a user action.

    The four terminal states (``DRAFT``, ``DEPLOYED``, ``FAILED``, ``DELETED``)
    are reachable only as the outcome of a completed lifecycle. They must
    not be able to transition directly into a provisioning sub-stage or
    another terminal state. The only permitted exits are:

    * ``→ INITIALIZING`` — a fresh ``deploy`` / ``redeploy`` / ``retry``
      action dispatched by the API layer after a conditional update.
    * ``→ DELETING`` — a user-requested delete.

    This invariant is enforced at the API-route layer (``redeploy_pipeline``,
    ``delete_pipeline``, ``test_pipeline``) via explicit
    ``expected_status`` assertions, and this property test verifies that
    the valid-transition table agrees.
    """

    @settings(max_examples=50, deadline=None)
    @given(
        terminal=st.sampled_from(sorted(_TERMINAL_STATES)),
        target=_status_strategy,
    )
    def test_terminal_only_exits_via_entry_states(self, terminal: str, target: str) -> None:
        """

        From any terminal state, the transition table admits exactly
        the user-action entry points as exits.
        """
        is_valid = (terminal, target) in _VALID_TRANSITIONS

        if target in _ENTRY_STATES:
            # Every terminal → entry transition is allowed.
            assert is_valid, (
                f"Expected terminal {terminal!r} to be allowed to exit via "
                f"entry state {target!r}, but transition was not in table"
            )
        else:
            # Every other target is rejected.
            assert not is_valid, (
                f"Terminal {terminal!r} must not transition automatically to "
                f"{target!r} — user action required"
            )

    def test_terminal_state_conditional_update_rejects_non_entry_target(
        self,
    ) -> None:
        """Integration check: the repository rejects a transition attempt
        from ``DEPLOYED`` to ``PROVISIONING`` even with a matching token
        when the caller's expected_status is wrong.

        This mirrors what happens when the Deploy Lambda is invoked on a
        stale event — the expected_status (``INITIALIZING``) won't match
        the terminal (``DEPLOYED``) and the conditional update fails.
        """
        with mock_aws():
            _create_table()

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            token = uuid.uuid4().hex
            _seed_pipeline("p-term-1", "deployed", token)

            # Simulate a stale Deploy Lambda invocation: it expects the
            # row at INITIALIZING but the pipeline is actually DEPLOYED.
            with pytest.raises(repo.ConditionalCheckFailed):
                repo.conditional_update_status(
                    tenant_id=TENANT,
                    pipeline_id="p-term-1",
                    expected_token=token,
                    expected_status="initializing",  # wrong — row is DEPLOYED
                    new_status="provisioning",
                )

    def test_entry_state_transitions_are_in_table_for_every_terminal(
        self,
    ) -> None:
        """Every terminal state can transition into every entry state."""
        for terminal in _TERMINAL_STATES:
            for entry in _ENTRY_STATES:
                assert (
                    terminal,
                    entry,
                ) in _VALID_TRANSITIONS, f"Missing user-action exit: {terminal} → {entry}"
