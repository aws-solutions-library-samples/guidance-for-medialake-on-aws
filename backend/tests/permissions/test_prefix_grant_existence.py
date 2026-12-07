"""How prefix grants resolve against the existence check.

This is the contested half of prefix grants, and the conflict is real rather than a detail: the
existence check's stated purpose is **anti-pre-authorization** — its error text says "a
grant cannot pre-authorize a namespace that has not been created" — and a prefix grant
**is** pre-authorization by design, since `acme.editorial.*` is meant to cover namespaces
that do not exist yet.

Applying the exact-name rule to a prefix would refuse *every* prefix grant. Dropping the
check for prefixes would let `acme.payroll` be pre-authorized before it exists, so whoever
later creates that namespace silently inherits a grant nobody reviewed.

The rule implemented: exact entries keep exact existence checking; a prefix entry requires
**at least one existing namespace under the prefix**. A typo like `acme.editrial.*` is
still rejected, while the forward coverage prefix matching exists for is permitted.
"""

from __future__ import annotations

import pytest
from domain.services import PermissionsService

from shared_utilities.exceptions import ValidationError


def _service(existing: set[str]) -> PermissionsService:
    return PermissionsService(
        repository=object(),
        namespace_lookup=lambda _tenant, name: name in existing,
        namespace_list=lambda _tenant: sorted(existing),
    )


def _grants(*namespaces: str) -> list[dict]:
    return [{"namespaces": list(namespaces), "actions": ["write"]}]


def _validate(service: PermissionsService, grants: list[dict]):
    return service._validate_metadata_grants("t1", grants)


# --------------------------------------------------------------------------- #
# Exact entries keep the existing rule
# --------------------------------------------------------------------------- #


class TestExactEntriesAreUnchanged:
    def test_an_existing_exact_namespace_is_accepted(self) -> None:
        _validate(_service({"acme.editorial"}), _grants("acme.editorial"))

    def test_a_missing_exact_namespace_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="does not exist"):
            _validate(_service(set()), _grants("acme.editorial"))

    def test_the_anti_pre_authorization_message_is_kept_for_exact_entries(self) -> None:
        """It is true of an exact entry, and only of an exact entry."""
        with pytest.raises(ValidationError) as caught:
            _validate(_service(set()), _grants("acme.editorial"))
        assert "cannot pre-authorize" in str(caught.value)

    def test_the_global_wildcard_needs_no_existence_check(self) -> None:
        _validate(_service(set()), _grants("*"))


# --------------------------------------------------------------------------- #
# Prefix entries get the subtree rule
# --------------------------------------------------------------------------- #


class TestPrefixEntriesNeedAnExistingSubtree:
    def test_a_prefix_over_an_existing_subtree_is_accepted(self) -> None:
        _validate(_service({"acme.editorial.news"}), _grants("acme.editorial.*"))

    def test_a_prefix_matching_the_root_itself_is_accepted(self) -> None:
        _validate(_service({"acme.editorial"}), _grants("acme.editorial.*"))

    def test_a_prefix_over_nothing_is_refused(self) -> None:
        """The typo case: `acme.editrial.*` matches nothing and must not read as a
        working grant over a whole team's namespaces."""
        with pytest.raises(ValidationError, match="covers no namespace"):
            _validate(_service({"acme.editorial.news"}), _grants("acme.editrial.*"))

    def test_the_refusal_explains_that_forward_coverage_is_intended(self) -> None:
        """Otherwise the message reads as "prefixes must name an existing namespace",
        which is the rule that would make prefix grants useless."""
        with pytest.raises(ValidationError) as caught:
            _validate(_service(set()), _grants("acme.*"))
        message = str(caught.value)
        assert "covers namespaces created later" in message
        assert "not required to name one that exists" in message

    def test_the_refusal_says_what_to_do(self) -> None:
        with pytest.raises(ValidationError) as caught:
            _validate(_service(set()), _grants("acme.*"))
        message = str(caught.value)
        assert "Create a namespace under 'acme' first" in message
        assert "correct the spelling" in message

    def test_the_anti_pre_authorization_message_is_NOT_used_for_a_prefix(self) -> None:
        """As it stood, that text would assert something false about a prefix grant."""
        with pytest.raises(ValidationError) as caught:
            _validate(_service(set()), _grants("acme.*"))
        assert "cannot pre-authorize" not in str(caught.value)

    def test_a_prefix_does_not_have_to_name_the_covered_namespaces(self) -> None:
        """The forward coverage the feature exists for: one existing child is enough, and
        namespaces created later are covered with no permission-set edit."""
        service = _service({"acme.editorial.news"})
        _validate(service, _grants("acme.editorial.*"))
        # `acme.editorial.sports` does not exist yet, and the grant already covers it.
        from shared_utilities.metadata_grants import namespace_under_prefix

        assert namespace_under_prefix("acme.editorial.sports", "acme.editorial.*") is True

    def test_a_sibling_subtree_does_not_satisfy_the_prefix(self) -> None:
        with pytest.raises(ValidationError, match="covers no namespace"):
            _validate(_service({"acme.finance.ledger"}), _grants("acme.editorial.*"))

    def test_a_deeper_descendant_satisfies_the_prefix(self) -> None:
        _validate(_service({"acme.editorial.news.uk"}), _grants("acme.editorial.*"))


class TestMixedGrants:
    def test_an_exact_and_a_prefix_entry_are_each_checked_by_their_own_rule(self) -> None:
        _validate(
            _service({"acme.finance", "acme.editorial.news"}),
            _grants("acme.finance", "acme.editorial.*"),
        )

    def test_a_bad_exact_entry_fails_even_when_the_prefix_is_fine(self) -> None:
        with pytest.raises(ValidationError, match="does not exist"):
            _validate(
                _service({"acme.editorial.news"}),
                _grants("acme.missing", "acme.editorial.*"),
            )

    def test_a_bad_prefix_fails_even_when_the_exact_entry_is_fine(self) -> None:
        with pytest.raises(ValidationError, match="covers no namespace"):
            _validate(
                _service({"acme.finance"}),
                _grants("acme.finance", "acme.editorial.*"),
            )


class TestFailClosed:
    def test_no_lister_refuses_every_prefix_grant(self) -> None:
        """Same posture `_existing_namespaces` already takes when the table is
        unconfigured: refuse rather than wave through."""
        service = PermissionsService(
            repository=object(),
            namespace_lookup=lambda _t, _n: True,
            namespace_list=None,
        )
        with pytest.raises(ValidationError, match="covers no namespace"):
            _validate(service, _grants("acme.*"))

    def test_no_lister_still_permits_exact_grants(self) -> None:
        """The prefix seam being absent must not break the path that never needed it."""
        service = PermissionsService(
            repository=object(),
            namespace_lookup=lambda _t, name: name == "acme.finance",
            namespace_list=None,
        )
        _validate(service, _grants("acme.finance"))

    def test_the_list_seam_is_a_real_constructor_parameter(self) -> None:
        """Not a duck-punched attribute: a seam only reachable by monkeypatching is one
        production can silently lack."""
        import inspect

        assert "namespace_list" in inspect.signature(PermissionsService.__init__).parameters


class TestTheRejectedAlternativeIsRecorded:
    def test_the_code_says_why_dropping_the_check_was_rejected(self) -> None:
        """`acme.payroll` could be pre-authorized before it exists, so whoever later
        creates that namespace silently inherits a grant nobody reviewed."""
        import inspect

        source = inspect.getsource(PermissionsService._validate_metadata_grants)
        assert "REJECTED" in source
        assert "payroll" in source
        assert "nobody reviewed" in source
