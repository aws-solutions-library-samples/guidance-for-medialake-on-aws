"""``resource_logical_id`` stability across releases — the planner's join key.

The update planner matches a tenant's live resource to a resource in a newer
release by logical id and has no other candidate: the runtime id is minted by the
destination, the standalone resource id and version change across releases as a
matter of course, and the display name is a substituted variable. So an undeclared
rename is not a cosmetic issue — the planner reads it as a removal plus an
unrelated addition, leaves the live resource orphaned, and creates a second copy
beside it. Silently, per tenant.

These tests pin the three ways a prior id may be accounted for (kept, declared
renamed, declared removed), and every way a declaration can lie.

Validates: prerequisite 1 (PRD OQ7)
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import LogicalIdStabilityError
from templates.domain.logical_id_stability import (
    assert_logical_ids_stable,
    logical_id_delta,
    predecessor_version,
)
from templates.domain.manifests import PackageResourceRef, RemovedResourceDecl


def _ref(logical_id: str, *, renamed_from: str | None = None) -> PackageResourceRef:
    return PackageResourceRef(
        logical_id=logical_id,
        kind="prompt",
        resource_ref="some-resource",
        version_range="^1.0.0",
        renamed_from=renamed_from,
    )


def _removed(logical_id: str) -> RemovedResourceDecl:
    return RemovedResourceDecl(
        logical_id=logical_id, reason="superseded by the combined review prompt"
    )


def _assert(prior, resources, removed=()):
    return assert_logical_ids_stable(
        package_id="sports-review-suite",
        version="2.0.0",
        prior_version="1.4.0",
        prior_logical_ids=prior,
        resources=resources,
        removed=removed,
    )


class TestPredecessor:
    """ "Prior release" is the SemVer predecessor, not the ``latest`` pointer.

    Back-ports are the reason. Publishing 1.2.5 after 1.3.0 exists is legitimate,
    and 1.2.5 may honestly lack a resource 1.3.0 added — judged against ``latest``
    that reads as an undeclared removal and the back-port is refused for being a
    back-port.
    """

    def test_highest_version_strictly_below(self) -> None:
        assert predecessor_version("2.0.0", ["1.0.0", "1.4.0", "1.2.0"]) == "1.4.0"

    def test_a_first_release_has_no_predecessor(self) -> None:
        assert predecessor_version("1.0.0", []) is None

    def test_a_back_port_is_judged_against_its_own_ancestor_not_latest(self) -> None:
        assert predecessor_version("1.2.5", ["1.2.4", "1.3.0", "2.0.0"]) == "1.2.4"

    def test_the_version_being_published_is_never_its_own_predecessor(self) -> None:
        assert predecessor_version("1.2.4", ["1.2.4"]) is None

    def test_a_damaged_stored_version_is_skipped_not_fatal(self) -> None:
        """A corrupt catalog row must not make an unrelated publish impossible.

        Skipping is safe in one direction only, and it is the permissive one: the
        lint compares against an older release, so it can under-constrain but never
        invent a violation.
        """
        assert predecessor_version("2.0.0", ["1.4.0", "not-a-version", ""]) == "1.4.0"


class TestAccountedFor:
    def test_keeping_every_id_is_stable(self) -> None:
        delta = _assert(["a", "b"], [_ref("a"), _ref("b")])
        assert delta.retained == ("a", "b")
        assert delta.undeclared_removals == ()

    def test_adding_an_id_is_stable(self) -> None:
        delta = _assert(["a"], [_ref("a"), _ref("b")])
        assert delta.added == ("b",)
        assert delta.retained == ("a",)

    def test_a_declared_rename_accounts_for_the_prior_id(self) -> None:
        delta = _assert(["a"], [_ref("b", renamed_from="a")])
        assert delta.renamed == (("a", "b"),)
        assert delta.undeclared_removals == ()
        # The successor is NOT also an addition: reporting it as both would make the
        # planner create a new resource *and* update the old one.
        assert delta.added == ()

    def test_a_declared_removal_accounts_for_the_prior_id(self) -> None:
        delta = _assert(["a", "b"], [_ref("a")], [_removed("b")])
        assert delta.declared_removals == ("b",)
        assert delta.undeclared_removals == ()

    def test_a_first_release_is_unconstrained(self) -> None:
        delta = _assert([], [_ref("a"), _ref("b")])
        assert delta.stable
        assert delta.added == ("a", "b")


class TestUndeclaredDrop:
    def test_dropping_an_id_is_refused(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a", "b"], [_ref("a")])
        assert "'b'" in str(exc.value)

    def test_the_refusal_names_both_remedies(self) -> None:
        """The message has to say what to do, because publish is the last moment.

        The author is present exactly once. A refusal that names the fault without
        the two ways out ("it was renamed" / "the drop is intended") sends them to
        read the source of a lint they have never seen.
        """
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [])
        message = str(exc.value)
        assert "renamed_from" in message
        assert "spec.removed_resources" in message

    def test_it_carries_the_error_code(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [])
        assert exc.value.error_code == "TEMPLATE-029"

    def test_a_rename_that_is_really_a_replacement_is_still_refused(self) -> None:
        """Adding a new id while dropping an old one, with nothing joining them.

        This is the exact shape of the failure the lint exists for, and the one that
        looks most innocent in review: the diff shows one resource going and another
        arriving, and nothing in it says whether they are the same thing.
        """
        with pytest.raises(LogicalIdStabilityError):
            _assert(["prompt.review"], [_ref("prompt.review.v2")])

    def test_every_dropped_id_is_named_at_once(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a", "b", "c"], [_ref("c")])
        message = str(exc.value)
        assert "'a'" in message
        assert "'b'" in message


class TestLyingDeclarations:
    """A broken declaration is worse than none: it *reads* as accounted for."""

    def test_renamed_from_an_id_the_prior_release_never_had(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("a"), _ref("c", renamed_from="typo")])
        assert "does not contain" in str(exc.value)

    def test_renamed_from_an_id_that_is_still_declared(self) -> None:
        """Two successors for one live resource, so the planner cannot pick."""
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("a"), _ref("b", renamed_from="a")])
        assert "two successors" in str(exc.value)

    def test_two_resources_claiming_the_same_ancestor(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("b", renamed_from="a"), _ref("c", renamed_from="a")])
        assert "cannot become several" in str(exc.value)

    def test_renamed_from_itself(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("a", renamed_from="a")])
        assert "itself" in str(exc.value)

    def test_removing_an_id_that_is_still_declared(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("a")], [_removed("a")])
        assert "still declared" in str(exc.value)

    def test_removing_an_id_the_prior_release_never_had(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("a")], [_removed("ghost")])
        assert "nothing to remove" in str(exc.value)

    def test_removed_and_renamed_at_once(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a"], [_ref("b", renamed_from="a")], [_removed("a")])
        assert "both removed and renamed" in str(exc.value)

    def test_the_same_id_removed_twice(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(["a", "b"], [_ref("b")], [_removed("a"), _removed("a")])
        assert "more than once" in str(exc.value)


class TestTotality:
    """The delta never raises, and reports every fault at once.

    Publish is the author's one moment. A lint that reported one fault per
    submission would spend that moment on a fix-and-resubmit loop.
    """

    def test_delta_is_total(self) -> None:
        delta = logical_id_delta(
            prior_logical_ids=["a", "b", "c"],
            resources=[_ref("a"), _ref("z", renamed_from="ghost")],
            removed=[_removed("nope")],
        )
        assert not delta.stable
        assert delta.undeclared_removals == ("b", "c")
        assert len(delta.contradictions) == 2

    def test_a_manifest_wrong_three_ways_says_so_three_ways(self) -> None:
        with pytest.raises(LogicalIdStabilityError) as exc:
            _assert(
                ["a", "b"],
                [_ref("z", renamed_from="ghost")],
                [_removed("also-ghost")],
            )
        message = str(exc.value)
        assert "'a'" in message and "'b'" in message
        assert "ghost" in message
        assert "also-ghost" in message

    def test_a_blank_rename_declaration_is_ignored_not_honoured(self) -> None:
        """Whitespace is not a declaration.

        A YAML author writing ``renamed_from:`` with nothing after it produces
        ``None``; writing ``renamed_from: " "`` produces a string. Treating the
        second as a real ancestor would make the lint pass on a manifest that
        declares nothing.
        """
        delta = logical_id_delta(prior_logical_ids=["a"], resources=[_ref("b", renamed_from="   ")])
        assert delta.undeclared_removals == ("a",)
        assert delta.contradictions == ()
