"""Tests for binding resolution.

Pure, because every rule under test is a rule about *what counts as answered*, and
those are the ones that read as arbitrary until you see what they prevent: a ref-keyed
answer map applying one node's credential to another, a scope gap treated as a refusal,
and "nobody looked" collapsed into "nothing matched".
"""

from __future__ import annotations

import pytest

from templates.domain.bindings import (
    IntegrationCandidate,
    ResolutionSource,
    auth_family,
    binding_key,
    candidate_from_wire,
    normalize_supplied,
    resolve_requirements,
    split_binding_key,
    stamp_scope_gaps,
    unresolved_required_refs,
    unsatisfied_activation_refs,
)


def _declared(**overrides):
    row = {
        "logical_node_ref": "node.notify",
        "node_type": "slack-post",
        "ref": "slack",
        "provider": "slack",
        "auth_type": "oauth2",
        "required": True,
        "required_scopes": ["chat:write"],
    }
    row.update(overrides)
    return row


def _candidate(**overrides):
    row = {
        "integration_id": "int-1",
        "auth_method": "oauth2",
        "provider": "slack",
        "name": "Marketing Slack",
        "granted_scopes": ["chat:write"],
    }
    row.update(overrides)
    return IntegrationCandidate(**row)


class TestBindingKey:
    def test_the_key_is_the_node_and_the_ref_together(self):
        # Bindings resolve per requirement *per node*. Two nodes wanting Slack are two
        # decisions the user may answer differently, and a ref-keyed map would apply the
        # first answer to both — configuring a resource against a credential the user
        # chose for something else.
        assert binding_key("node.a", "slack") != binding_key("node.b", "slack")

    def test_the_key_round_trips(self):
        assert split_binding_key(binding_key("node.a.b", "slack")) == ("node.a.b", "slack")

    def test_a_node_ref_containing_a_colon_still_splits(self):
        # A single-colon separator would break here, and the failure is silent: the key
        # would match no requirement and the binding would look unsupplied.
        assert split_binding_key(binding_key("ns:node.a", "slack:prod")) == (
            "ns:node.a",
            "slack:prod",
        )


class TestNormalizeSupplied:
    def test_an_object_answer_is_kept(self):
        assert normalize_supplied({"k": {"integration_id": "int-1"}}) == {
            "k": {"integration_id": "int-1"}
        }

    def test_a_bare_string_is_the_same_answer_with_less_ceremony(self):
        assert normalize_supplied({"k": "int-1"}) == {"k": {"integration_id": "int-1"}}

    def test_a_camel_cased_answer_is_read(self):
        # This map's *values* are pass-through JSON: the request model declares
        # `bindings` as a free-form dict so the keys survive verbatim (they carry a node
        # ref), which means the nested object is not case-mapped on the way in either.
        # Reading only `integration_id` would drop every answer a camelCase client sent,
        # silently, as an unresolved requirement.
        assert normalize_supplied({"k": {"integrationId": "int-1"}})["k"]["integration_id"] == (
            "int-1"
        )

    def test_nonsense_is_dropped_rather_than_half_read(self):
        assert normalize_supplied({"k": 7, "j": None}) == {}

    def test_none_is_an_empty_map(self):
        assert normalize_supplied(None) == {}


class TestUnansweredRequirements:
    def test_a_required_binding_with_no_answer_needs_a_decision(self):
        rows = resolve_requirements([_declared()])
        assert rows[0].resolved is False
        assert rows[0].needs_decision is True
        assert rows[0].source == ResolutionSource.UNRESOLVED

    def test_an_optional_binding_with_no_answer_does_not_park_the_job(self):
        # It is a capability the resource can run without. Parking on it would stop an
        # import for something the content itself called optional.
        rows = resolve_requirements([_declared(required=False)])
        assert rows[0].needs_decision is False

    def test_the_node_is_always_named(self):
        # A parked job must name each unresolved requirement against its node.
        # "Slack" is not an actionable answer when four nodes want Slack.
        rows = resolve_requirements([_declared(logical_node_ref="node.notify")])
        assert rows[0].logical_node_ref == "node.notify"
        assert rows[0].node_type == "slack-post"

    def test_unresolved_refs_are_keys_not_bare_refs(self):
        rows = resolve_requirements(
            [_declared(logical_node_ref="node.a"), _declared(logical_node_ref="node.b")]
        )
        assert unresolved_required_refs(rows) == ("node.a::slack", "node.b::slack")

    def test_the_row_order_is_the_plans_order(self):
        rows = resolve_requirements([_declared(ref="a"), _declared(ref="b"), _declared(ref="c")])
        assert [row.ref for row in rows] == ["a", "b", "c"]

    def test_no_requirements_is_no_rows(self):
        assert resolve_requirements([]) == ()


class TestSuppliedAnswers:
    def test_a_supplied_answer_resolves_the_requirement(self):
        rows = resolve_requirements(
            [_declared()], {"node.notify::slack": {"integration_id": "int-9"}}
        )
        assert rows[0].resolved is True
        assert rows[0].integration_id == "int-9"
        assert rows[0].source == ResolutionSource.SUPPLIED
        assert unresolved_required_refs(rows) == ()

    def test_an_answer_for_a_different_node_does_not_resolve_this_one(self):
        rows = resolve_requirements(
            [_declared(logical_node_ref="node.a"), _declared(logical_node_ref="node.b")],
            {"node.a::slack": "int-1"},
        )
        assert rows[0].resolved is True
        assert rows[1].resolved is False
        assert unresolved_required_refs(rows) == ("node.b::slack",)

    def test_a_ref_keyed_answer_resolves_nothing(self):
        # The bug this key shape exists to make impossible.
        rows = resolve_requirements([_declared()], {"slack": "int-1"})
        assert rows[0].resolved is False


class TestAutoMatch:
    """Exactly one candidate is applied; zero or many are asked about."""

    def test_exactly_one_candidate_is_applied_without_asking(self):
        rows = resolve_requirements([_declared()], None, [_candidate()])
        assert rows[0].resolved is True
        assert rows[0].source == ResolutionSource.AUTO_MATCHED
        assert rows[0].candidates == []

    def test_two_candidates_are_presented_rather_than_guessed(self):
        rows = resolve_requirements(
            [_declared()],
            None,
            [_candidate(integration_id="int-1"), _candidate(integration_id="int-2")],
        )
        assert rows[0].resolved is False
        assert rows[0].needs_decision is True
        assert [c.integration_id for c in rows[0].candidates] == ["int-1", "int-2"]

    def test_zero_candidates_is_unresolved_with_an_empty_offer(self):
        # Distinct from "nobody looked": an empty candidate list is what tells the
        # surface to offer a create-inline handoff.
        rows = resolve_requirements([_declared()], None, [_candidate(provider="teams")])
        assert rows[0].resolved is False
        assert rows[0].candidates == []

    def test_nobody_looking_is_not_the_same_as_nothing_matching(self):
        looked = resolve_requirements([_declared()], None, [])
        unlooked = resolve_requirements([_declared()], None, None)
        # Both unresolved, but only the first has been *asked*. The distinction is what
        # keeps a failed integrations read from rendering as "you have no integrations".
        assert looked[0].resolved is False
        assert unlooked[0].resolved is False
        assert unlooked[0].source == ResolutionSource.UNRESOLVED

    def test_matching_keys_on_type_and_provider_only(self):
        rows = resolve_requirements(
            [_declared(auth_type="oauth2", provider="slack")],
            None,
            [
                _candidate(integration_id="wrong-type", auth_method="api_key"),
                _candidate(integration_id="wrong-provider", provider="teams"),
                _candidate(integration_id="right"),
            ],
        )
        assert rows[0].integration_id == "right"

    @pytest.mark.parametrize(
        "auth_method", ["oauth2", "oauth2_client_credentials", "oauth2_authorization_code"]
    )
    def test_an_oauth2_grant_matches_the_family_a_manifest_names(self, auth_method):
        # The Integrations domain distinguishes the *grant*; a manifest names the
        # *family*, because a package author knows their node needs OAuth and has no
        # business knowing which grant a tenant happens to use. Comparing the spellings
        # directly would match nothing, ever — and silently, so the whole auto-match
        # feature would look like it had simply never found anything.
        rows = resolve_requirements(
            [_declared(auth_type="oauth2")], None, [_candidate(auth_method=auth_method)]
        )
        assert rows[0].resolved is True

    def test_a_different_auth_family_is_not_a_candidate(self):
        rows = resolve_requirements(
            [_declared(auth_type="oauth2")], None, [_candidate(auth_method="api_key")]
        )
        assert rows[0].resolved is False
        assert rows[0].candidates == []

    def test_the_integration_name_plays_no_part(self):
        # Matching on a name would make an import's behaviour depend on what somebody
        # typed in a different service, and a rename would silently re-point a binding.
        rows = resolve_requirements(
            [_declared(ref="slack")], None, [_candidate(name="nothing like the ref")]
        )
        assert rows[0].resolved is True

    def test_a_supplied_answer_wins_over_a_match(self):
        rows = resolve_requirements(
            [_declared()],
            {"node.notify::slack": "int-chosen"},
            [_candidate(integration_id="int-auto")],
        )
        assert rows[0].integration_id == "int-chosen"
        assert rows[0].source == ResolutionSource.SUPPLIED


class TestScopeGap:
    def test_an_under_scoped_candidate_is_still_a_candidate(self):
        # Excluding it would turn a warning into a dead end for a user who has exactly
        # one integration.
        rows = resolve_requirements(
            [_declared(required_scopes=["chat:write", "files:read"])],
            None,
            [
                _candidate(integration_id="a", granted_scopes=["chat:write"]),
                _candidate(integration_id="b", granted_scopes=["chat:write"]),
            ],
        )
        assert [c.integration_id for c in rows[0].candidates] == ["a", "b"]

    def test_the_gap_is_named_when_one_is_chosen(self):
        rows = resolve_requirements(
            [_declared(required_scopes=["chat:write", "files:read"])],
            {"node.notify::slack": "int-1"},
            [_candidate(granted_scopes=["chat:write"])],
        )
        assert rows[0].resolved is True
        assert rows[0].scope_gap == ["files:read"]

    def test_a_gap_does_not_park_the_job(self):
        # Selectable with a warning. The import proceeds.
        rows = resolve_requirements(
            [_declared(required_scopes=["files:read"])],
            {"node.notify::slack": "int-1"},
            [_candidate(granted_scopes=[])],
        )
        assert unresolved_required_refs(rows) == ()

    def test_a_gap_never_satisfies_the_activation_gate(self):
        # The resource lands created_inactive with the gap named, because
        # activating against a credential that cannot do the work produces something
        # that looks live and fails on first use.
        rows = resolve_requirements(
            [_declared(required_scopes=["files:read"])],
            {"node.notify::slack": "int-1"},
            [_candidate(granted_scopes=[])],
        )
        assert rows[0].satisfies_activation is False
        assert unsatisfied_activation_refs(rows) == ("node.notify::slack",)

    def test_a_fully_scoped_binding_satisfies_activation(self):
        rows = resolve_requirements(
            [_declared(required_scopes=["chat:write"])],
            {"node.notify::slack": "int-1"},
            [_candidate(granted_scopes=["chat:write", "files:read"])],
        )
        assert rows[0].scope_gap == []
        assert rows[0].satisfies_activation is True
        assert unsatisfied_activation_refs(rows) == ()

    def test_an_unknown_integration_reports_no_gap_rather_than_a_total_one(self):
        # We have not looked. Reporting every scope as missing would make an
        # un-enumerated integration list read as a broken credential.
        rows = resolve_requirements(
            [_declared(required_scopes=["chat:write"])], {"node.notify::slack": "int-unknown"}
        )
        assert rows[0].scope_gap == []
        assert rows[0].satisfies_activation is True

    def test_a_requirement_declaring_no_scopes_has_no_gap(self):
        rows = resolve_requirements(
            [_declared(required_scopes=[])],
            {"node.notify::slack": "int-1"},
            [_candidate(granted_scopes=[])],
        )
        assert rows[0].scope_gap == []


class TestParkAndActivationAreDifferentQuestions:
    def test_the_two_predicates_are_asserted_side_by_side(self):
        # They have opposite effects on the same uncertainty: an unresolved requirement
        # *parks*, an under-scoped one *proceeds and lands inactive*. One shared
        # "problems" helper would have to be wrong for one of them.
        rows = resolve_requirements(
            [
                # No candidate exists for this provider, so it stays unanswered.
                _declared(logical_node_ref="node.unanswered", ref="teams", provider="teams"),
                _declared(logical_node_ref="node.underscoped", required_scopes=["files:read"]),
            ],
            {"node.underscoped::slack": "int-1"},
            [_candidate(granted_scopes=[])],
        )
        assert unresolved_required_refs(rows) == ("node.unanswered::teams",)
        assert unsatisfied_activation_refs(rows) == ("node.underscoped::slack",)


class TestApiShape:
    @pytest.mark.parametrize(
        "field",
        ["logical_node_ref", "node_type", "ref", "provider", "auth_type", "required"],
    )
    def test_every_field_a_surface_needs_to_label_a_control_is_present(self, field):
        payload = resolve_requirements([_declared()])[0].to_api_response()
        assert field in payload

    def test_the_derived_flags_are_on_the_wire(self):
        # Rendered verbatim. A client deriving `needs_decision` would be a
        # second implementation of the binding rules.
        payload = resolve_requirements([_declared()])[0].to_api_response()
        assert payload["resolved"] is False
        assert payload["needs_decision"] is True
        assert payload["satisfies_activation"] is False


class TestCandidateFromWire:
    """Adapting the Integrations list read."""

    def test_a_camel_cased_row_is_read(self):
        candidate = candidate_from_wire(
            {
                "integrationId": "int-1",
                "provider": "slack",
                "authMethod": "oauth2_authorization_code",
                "displayName": "Marketing Slack",
                "oauthConfig": {"scopes": ["chat:write"]},
                "status": "active",
            }
        )
        assert candidate.integration_id == "int-1"
        assert candidate.auth_method == "oauth2_authorization_code"
        assert candidate.granted_scopes == ["chat:write"]
        assert candidate.name == "Marketing Slack"

    def test_a_snake_cased_row_is_read(self):
        candidate = candidate_from_wire(
            {"integration_id": "int-1", "provider": "slack", "auth_method": "api_key"}
        )
        assert candidate.integration_id == "int-1"
        assert candidate.auth_method == "api_key"

    def test_the_frontend_compatibility_id_is_accepted(self):
        # The list route stamps `id` for the frontend and may be the only key present.
        assert candidate_from_wire({"id": "int-1", "provider": "slack"}).integration_id == "int-1"

    @pytest.mark.parametrize("row", [{"provider": "slack"}, {"integration_id": "int-1"}, {}])
    def test_a_row_that_cannot_be_matched_is_dropped(self, row):
        # Offering it as a choice would be offering a credential that matches nothing.
        assert candidate_from_wire(row) is None

    def test_an_integration_with_no_declared_scopes_grants_none(self):
        candidate = candidate_from_wire(
            {"id": "int-1", "provider": "slack", "auth_method": "oauth2"}
        )
        assert candidate.granted_scopes == []


class TestAuthFamily:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("oauth2", "oauth2"),
            ("oauth2_client_credentials", "oauth2"),
            ("OAuth2_Authorization_Code", "oauth2"),
            ("api_key", "api_key"),
            ("basic_auth", "basic_auth"),
            ("", ""),
        ],
    )
    def test_families_normalize(self, value, expected):
        assert auth_family(value) == expected


class TestFrozenScopeGap:
    """The gap the user accepted is the gap that holds."""

    KEY = "node.notify::slack"

    def test_an_answer_is_stamped_with_the_gap_it_was_accepted_with(self):
        stamped = stamp_scope_gaps(
            [_declared(required_scopes=["chat:write", "files:read"])],
            {self.KEY: "int-1"},
            [_candidate(granted_scopes=["chat:write"])],
        )
        assert stamped[self.KEY] == {"integration_id": "int-1", "scope_gap": ["files:read"]}

    def test_a_sufficient_answer_is_stamped_with_an_empty_gap(self):
        # A positive statement that it *was* checked and *was* fine. Storing nothing here
        # would leave the question open, and with no candidate list later it would come
        # back "unknown".
        stamped = stamp_scope_gaps(
            [_declared(required_scopes=["chat:write"])],
            {self.KEY: "int-1"},
            [_candidate(granted_scopes=["chat:write"])],
        )
        assert stamped[self.KEY]["scope_gap"] == []

    def test_nothing_is_stamped_when_there_was_no_list_to_check_against(self):
        # "We could not check" must stay distinguishable from "we checked and it was fine".
        stamped = stamp_scope_gaps([_declared()], {self.KEY: "int-1"}, None)
        assert "scope_gap" not in stamped[self.KEY]

    def test_the_frozen_gap_survives_a_later_read_with_no_candidates(self):
        # This is the whole point. The activation decision happens minutes later, in a
        # task that does not read the tenant's integrations — and must not, or a scope
        # granted elsewhere in the meantime would silently activate a resource the user
        # was told would be inactive.
        declared = [_declared(required_scopes=["chat:write", "files:read"])]
        stamped = stamp_scope_gaps(
            declared, {self.KEY: "int-1"}, [_candidate(granted_scopes=["chat:write"])]
        )
        rows = resolve_requirements(declared, stamped)
        assert rows[0].scope_gap == ["files:read"]
        assert rows[0].satisfies_activation is False
        assert unsatisfied_activation_refs(rows) == (self.KEY,)

    def test_a_frozen_empty_gap_is_not_recomputed_into_unknown(self):
        declared = [_declared(required_scopes=["chat:write"])]
        stamped = stamp_scope_gaps(
            declared, {self.KEY: "int-1"}, [_candidate(granted_scopes=["chat:write"])]
        )
        rows = resolve_requirements(declared, stamped)
        assert rows[0].scope_gap == []
        assert rows[0].satisfies_activation is True

    def test_a_camel_cased_frozen_gap_is_read(self):
        rows = resolve_requirements(
            [_declared(required_scopes=["files:read"])],
            {self.KEY: {"integrationId": "int-1", "scopeGap": ["files:read"]}},
        )
        assert rows[0].scope_gap == ["files:read"]

    def test_an_unanswered_requirement_is_passed_through_unstamped(self):
        stamped = stamp_scope_gaps([_declared()], {}, [_candidate()])
        assert stamped == {}
