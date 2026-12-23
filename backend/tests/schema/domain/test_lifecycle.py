"""The lifecycle is driven by the frozen contract, not re-encoded.

Two of the four acceptance criteria are cross-cutting rather than per-route: lifecycle transitions
must come from `contracts/schema/lifecycle.json`, and `If-Match` must be enforced on
every mutating operation. Built as their own modules ahead of the 33 route operations
because the alternative is each operation deciding for itself — which is how "prose
transition rules get re-derived differently by each implementer", the sentence the
contract opens with. Thirty-three chances to get it slightly differently wrong is not a risk worth
taking for the convenience of inlining a dict.

The tests here are mostly about *distinctions the contract makes that a translation would
flatten*. Each flattening is individually tempting and individually breaks something real:

* `acceptsWrites` is not a boolean — it is `False` or one of two strings naming the gate.
* `pinnable` and `resolvable` are different flags, and `deprecated` is the state that
  proves it.
* `initial` differs per lifecycle: a `BlockVersion` starts `draft`, a `Block` starts
  **active**.
* the block lifecycle's actions are `deprecateBlock` / `archiveBlock`, not `deprecate` /
  `archive`.

Covers SCHEMA-059.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from domain import lifecycle as lifecycle_module
from domain.catalog import SYSTEM_BLOCKS
from domain.errors import IllegalTransitionError
from domain.lifecycle import (
    FIRST_MAJOR,
    LIFECYCLE_BLOCK,
    LIFECYCLE_BLOCK_VERSION,
    UnknownLifecycleError,
    accepts_writes,
    assert_transition_legal,
    initial_state,
    is_mutable,
    is_pinnable,
    is_resolvable,
    is_terminal,
    legal_targets,
    lifecycle_names,
    load_lifecycle_contract,
    preconditions_for,
    state_names,
    transition_for_action,
    transitions_from,
)

_REPO = Path(__file__).resolve().parents[4]
_CONTRACT = _REPO / "contracts" / "schema" / "lifecycle.json"
_SHIPPED = _REPO / "backend" / "src" / "schema" / "domain" / "lifecycle.json"


# ---------------------------------------------------------------------------
# One copy of the contract, and how it reaches the Lambda
# ---------------------------------------------------------------------------


class TestThereIsOneContract:
    def test_the_contract_path_is_a_link_to_the_shipped_file(self):
        """`contracts/schema/lifecycle.json` and the file the module reads are one file.

        A copy would need a drift gate; a symlink cannot drift. The contract suite and the
        consumers manifest watch the contract path, and the module reads the domain path.
        """
        assert _CONTRACT.is_symlink(), "contracts/schema/lifecycle.json must be a symlink"
        assert _CONTRACT.resolve() == _SHIPPED.resolve()

    def test_the_module_reads_the_shipped_file(self):
        """A runtime read of `contracts/…` raises `FileNotFoundError` in a deployed Lambda,
        because the domain layer ships `domain/` and nothing from `contracts/`."""
        assert lifecycle_module._CONTRACT_PATH.resolve() == _SHIPPED.resolve()

    def test_the_domain_layer_does_not_bundle_contracts(self):
        """If the layer ever bundled `contracts/`, the module could read the contract path
        directly and the link would be unnecessary — this fails so that is noticed."""
        layer = (_REPO / "layers" / "domain-schema" / "pyproject.toml").read_text(encoding="utf-8")
        assert "backend/src/schema/domain" in layer
        assert "contracts" not in layer

    def test_the_layer_build_copies_the_directory_not_a_python_glob(self):
        """The JSON only reaches runtime because the buildspec copies the whole `domain`
        directory. A `*.py` glob or a `--include='*.py'` would drop the contract silently —
        and the failure would be a `FileNotFoundError` on the first lifecycle check in a
        deployed Lambda, with every unit test still green.
        """
        buildspec = (_REPO / "layers" / "buildspecs" / "build-domain-layer.yml").read_text(
            encoding="utf-8"
        )
        assert 'cp -r "$DOMAIN_SRC/domain"' in buildspec, (
            "the domain layer no longer copies its source directory wholesale; confirm "
            "lifecycle.json still reaches the Lambda before changing this test"
        )
        # Only compiled artefacts may be pruned. Anything else pruned by extension could
        # take the contract with it.
        pruned = [
            line.strip()
            for line in buildspec.splitlines()
            if "-delete" in line or "--exclude" in line
        ]
        for line in pruned:
            assert ".pyc" in line or ".pyo" in line or "__pycache__" in line, (
                f"the layer build prunes {line!r}, which may remove non-Python resources "
                "the domain now depends on at runtime"
            )

    def test_the_contract_is_parsed_once(self):
        """A Lambda container serves many requests and the file does not change within one.
        An uncached read makes every legality check a disk hit."""
        load_lifecycle_contract.cache_clear()
        first = load_lifecycle_contract()
        second = load_lifecycle_contract()
        assert first is second


# ---------------------------------------------------------------------------
# Distinctions a translation would flatten
# ---------------------------------------------------------------------------


class TestAcceptsWritesIsNotABoolean:
    """The most dangerous flattening in the document."""

    def test_active_accepts_writes(self):
        """A write to a tenant index still being mapped is parked and retried by the
        indexer, so an active major accepts writes outright."""
        assert accepts_writes(LIFECYCLE_BLOCK_VERSION, "active") is True

    def test_deprecated_returns_its_own_narrower_gate(self):
        """`existing-assignments-only` is a third answer, not a synonym for either
        boolean: a deprecated major keeps accepting writes from mounts that already pin it
        and refuses new ones."""
        assert accepts_writes(LIFECYCLE_BLOCK_VERSION, "deprecated") == "existing-assignments-only"

    def test_draft_is_a_real_false(self):
        assert accepts_writes(LIFECYCLE_BLOCK_VERSION, "draft") is False

    def test_an_unrecognised_gate_fails_rather_than_being_coerced(self):
        """A NEW write gate is a decision that needs handling at every call site. Coercing
        an unknown string to a boolean would silently pick one of the two wrong answers."""
        contract = load_lifecycle_contract()
        original = contract["lifecycles"][LIFECYCLE_BLOCK_VERSION]["states"]["active"][
            "acceptsWrites"
        ]
        contract["lifecycles"][LIFECYCLE_BLOCK_VERSION]["states"]["active"]["acceptsWrites"] = (
            "gated-by-something-new"
        )
        try:
            with pytest.raises(UnknownLifecycleError, match="does not "):
                accepts_writes(LIFECYCLE_BLOCK_VERSION, "active")
        finally:
            contract["lifecycles"][LIFECYCLE_BLOCK_VERSION]["states"]["active"]["acceptsWrites"] = (
                original
            )


class TestPinnableAndResolvableAreDifferentFlags:
    def test_deprecated_resolves_but_cannot_be_newly_pinned(self):
        """This single state is what makes deprecation different from archival. Collapse
        the two flags and you get one of two failures: every deprecated mount breaks, or a
        new mount lands on a deprecated major."""
        assert is_resolvable(LIFECYCLE_BLOCK_VERSION, "deprecated") is True
        assert is_pinnable(LIFECYCLE_BLOCK_VERSION, "deprecated") is False

    def test_active_is_both(self):
        assert is_pinnable(LIFECYCLE_BLOCK_VERSION, "active") is True
        assert is_resolvable(LIFECYCLE_BLOCK_VERSION, "active") is True

    def test_draft_is_neither(self):
        assert is_pinnable(LIFECYCLE_BLOCK_VERSION, "draft") is False
        assert is_resolvable(LIFECYCLE_BLOCK_VERSION, "draft") is False

    def test_only_a_draft_is_mutable(self):
        """Immutability at `draft -> active` is what makes a major reproducible and its
        content hash stable — and therefore what makes pin-major/resolve-at-read a
        versioning scheme rather than a convention."""
        mutable = [
            state
            for state in state_names(LIFECYCLE_BLOCK_VERSION)
            if is_mutable(LIFECYCLE_BLOCK_VERSION, state)
        ]
        assert mutable == ["draft"]


class TestTheTwoLifecyclesAreNotInterchangeable:
    def test_a_block_starts_active_and_a_version_starts_draft(self):
        """Assuming one initial state for both is the obvious shortcut and it is wrong: a
        block is a container, not a contract, so there is nothing about it to publish."""
        assert initial_state(LIFECYCLE_BLOCK_VERSION) == "draft"
        assert initial_state(LIFECYCLE_BLOCK) == "active"

    def test_the_block_actions_are_distinctly_named(self):
        """`deprecateBlock` / `archiveBlock`, not `deprecate` / `archive`. Both lifecycles
        are reachable from one service, so one name meaning two transitions would make the
        action lookup ambiguous — and the ambiguity would resolve differently depending on
        which lifecycle a caller passed."""
        assert transition_for_action(LIFECYCLE_BLOCK, "deprecateBlock").target == "deprecated"
        assert transition_for_action(LIFECYCLE_BLOCK, "archiveBlock").target == "archived"
        with pytest.raises(UnknownLifecycleError):
            transition_for_action(LIFECYCLE_BLOCK, "deprecate")

    def test_both_lifecycles_are_exposed(self):
        assert set(lifecycle_names()) == {LIFECYCLE_BLOCK_VERSION, LIFECYCLE_BLOCK}

    def test_states_come_back_in_lifecycle_order_not_sorted(self):
        """Sorting would put `active` before `draft`, which is neither the contract's order
        nor how a UI should render the progression."""
        assert state_names(LIFECYCLE_BLOCK_VERSION) == (
            "draft",
            "active",
            "deprecated",
            "superseded",
            "archived",
        )


# ---------------------------------------------------------------------------
# Legality
# ---------------------------------------------------------------------------


class TestTransitionLegality:
    @pytest.mark.parametrize(
        ("current", "target"),
        [("draft", "active"), ("active", "deprecated"), ("deprecated", "archived")],
    )
    def test_the_contract_path_is_legal(self, current, target):
        transition = assert_transition_legal(LIFECYCLE_BLOCK_VERSION, current, target)
        assert (transition.source, transition.target) == (current, target)

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            ("draft", "deprecated"),  # skipping publication
            ("draft", "archived"),
            ("active", "draft"),  # un-publishing an immutable major
            ("active", "archived"),  # skipping deprecation
            ("deprecated", "active"),  # un-deprecating
            ("archived", "active"),  # resurrecting a terminal state
        ],
    )
    def test_everything_else_is_refused(self, current, target):
        with pytest.raises(IllegalTransitionError):
            assert_transition_legal(LIFECYCLE_BLOCK_VERSION, current, target)

    def test_the_refusal_names_what_is_legal(self):
        """`SCHEMA-059`'s response carries `currentStatus` and the legal transitions from
        it. A refusal that does not say what *is* legal makes the caller guess, and a
        guessing caller retries."""
        with pytest.raises(IllegalTransitionError) as excinfo:
            assert_transition_legal(LIFECYCLE_BLOCK_VERSION, "draft", "archived")
        message = str(excinfo.value)
        assert "'draft'" in message
        assert "active" in message
        assert "SCHEMA-059" in message

    def test_a_terminal_state_says_so_rather_than_listing_nothing(self):
        """ "the legal transitions are: " followed by silence reads as a bug in the error
        message. Naming terminality is the actionable answer."""
        with pytest.raises(IllegalTransitionError) as excinfo:
            assert_transition_legal(LIFECYCLE_BLOCK_VERSION, "archived", "active")
        assert "terminal" in str(excinfo.value)

    def test_the_error_code_is_the_contract_s(self):
        with pytest.raises(IllegalTransitionError) as excinfo:
            assert_transition_legal(LIFECYCLE_BLOCK, "archived", "active")
        assert excinfo.value.error_code == "SCHEMA-059"

    def test_a_legal_transition_returns_everything_the_route_needs(self):
        """Returned from the SAME lookup that authorised the move. Two lookups is how a
        route ends up emitting the right event with the wrong status code."""
        transition = assert_transition_legal(LIFECYCLE_BLOCK_VERSION, "draft", "active")
        assert transition.action == "publish"
        assert transition.permission == "schemas:publish"
        assert transition.http_success == 200
        assert transition.emits == ("BlockVersionPublished",)
        assert transition.is_atomic
        assert transition.route.endswith("/publish")

    def test_publish_is_200_and_one_transaction(self):
        """The version row and its outbox entry commit together, so the major is
        active when the response is sent; the indexes service maps it per tenant."""
        publish = transition_for_action(LIFECYCLE_BLOCK_VERSION, "publish")
        assert publish.http_success == 200
        assert "one transaction" in publish.notes

    def test_deprecate_and_archive_are_both_200(self):
        for action in ("deprecate", "archive"):
            assert transition_for_action(LIFECYCLE_BLOCK_VERSION, action).http_success == 200

    def test_terminality_matches_the_absence_of_outward_transitions(self):
        """Two statements of one fact — `terminal: [...]` and an empty transition list —
        and they must agree, or one of them is decoration."""
        for lifecycle in lifecycle_names():
            for state in state_names(lifecycle):
                assert is_terminal(lifecycle, state) == (
                    transitions_from(lifecycle, state) == ()
                ), f"{lifecycle}.{state}"


class TestPreconditionsAreLabelsNotEvaluations:
    def test_the_labels_come_back_verbatim(self):
        """Handed back as text on purpose. "every referenced fieldId exists and is readable
        in this tenant" needs a repository and a tenant context; "status == draft" does
        not. A function evaluating the cheap ones and silently skipping the rest would give
        a caller no way to know which half it got — and the expensive ones are the ones
        that matter."""
        preconditions = preconditions_for(LIFECYCLE_BLOCK_VERSION, "publish")
        assert "status == draft" in preconditions
        assert any("granularityPolicy" in p for p in preconditions)
        assert any("unique" in p for p in preconditions)

    def test_archive_carries_the_last_live_major_precondition(self):
        """Archiving the last live major leaves the block with nothing to validate against,
        so the contract names the confirmation it needs. No mount check: other services hold
        bindings this one never reads."""
        preconditions = preconditions_for(LIFECYCLE_BLOCK_VERSION, "archive")
        assert any("last live major" in p for p in preconditions)
        assert not any("mount" in p.lower() for p in preconditions)

    def test_every_transition_declares_at_least_one_precondition(self):
        """A transition with none would be legal from any state that reaches it, which the
        `from` field already says — so an empty list means the contract forgot rather than
        that the transition is unconditional."""
        for lifecycle in lifecycle_names():
            for state in state_names(lifecycle):
                for transition in transitions_from(lifecycle, state):
                    assert transition.preconditions, f"{lifecycle}.{transition.action}"

    def test_the_module_does_not_pretend_to_evaluate_them(self):
        """No comparison against a status inside the precondition handling — if this module
        started interpreting `"status == draft"` it would be parsing prose, and the next
        precondition it could not parse would be silently ignored."""
        source = inspect.getsource(lifecycle_module.preconditions_for)
        assert "==" not in source.replace('"status == draft"', "")


class TestUnknownNamesFailLoudly:
    def test_an_unknown_lifecycle_raises(self):
        with pytest.raises(UnknownLifecycleError, match="No lifecycle"):
            state_names("profile")

    @pytest.mark.parametrize(
        "call",
        [
            lambda: is_mutable(LIFECYCLE_BLOCK_VERSION, "retired"),
            lambda: is_pinnable(LIFECYCLE_BLOCK_VERSION, "retired"),
            lambda: transitions_from(LIFECYCLE_BLOCK_VERSION, "retired"),
            lambda: legal_targets(LIFECYCLE_BLOCK_VERSION, "retired"),
            lambda: is_terminal(LIFECYCLE_BLOCK_VERSION, "retired"),
        ],
    )
    def test_an_unknown_state_raises_rather_than_answering_false(self, call):
        """Answering "not legal" for a typo'd state would let a programming mistake read as
        a legitimate refusal — and the refusal would be indistinguishable, in a log, from
        the guard working."""
        with pytest.raises(UnknownLifecycleError, match="no state"):
            call()

    def test_assert_transition_legal_rejects_an_unknown_state_before_deciding(self):
        """Order matters: an unknown TARGET must raise `UnknownLifecycleError`, not
        `IllegalTransitionError`. The second would tell a caller its transition was refused
        by policy when in fact its state name does not exist."""
        with pytest.raises(UnknownLifecycleError):
            assert_transition_legal(LIFECYCLE_BLOCK_VERSION, "draft", "publushed")


class TestMajorsStartAtOne:
    """A published major is a contract others pin, so there is no 0.x line."""

    def test_the_first_major_is_one(self):
        assert FIRST_MAJOR == 1

    def test_every_seeded_block_publishes_on_or_after_the_first_major(self):
        assert SYSTEM_BLOCKS
        assert all(block.major >= FIRST_MAJOR for block in SYSTEM_BLOCKS)
