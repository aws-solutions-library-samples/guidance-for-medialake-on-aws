"""The release-body half of the re-adopt decision.

``readopt_decision`` answers what Templates can answer. This module answers what only
the BODY can: whether the write path would refuse the import after accepting the job.
The rows below are about the two refusals the shipped catalog actually produces —
platform-scope seeds and archetype placeholders — plus the substitution that makes the
diff compare like with like.

Each fixture body is the shape of a real shipped release, not an invention:
``extensions/templates/resources/entity-views/person-entity-view/1.0.0/body.json``
carries ``"scope": "platform"``; the four ``entity-view-archetype-*`` bodies carry
``"entityTypeId": "${entity_type_id}"`` with ``"scope": "tenant"``.

"""

from __future__ import annotations

import pytest
from domain.view_readopt import (
    READOPT_REASON_PLATFORM_SCOPE_SOURCE,
    READOPT_REASON_RELEASE_UNREADABLE,
    READOPT_REASON_VARIABLES_REQUIRED,
    refine_decision,
    resolve_release,
)
from domain.view_update_availability import ReAdoptDecision

AVAILABLE = ReAdoptDecision(
    available=True, plane="resource", entry_id="entity-view-archetype-media", version="1.1.0"
)


def _archetype(**overrides):
    body = {
        "schemaVersion": "1",
        "entityTypeId": "${entity_type_id}",
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "sections": [{"id": "assets", "component": "asset-gallery", "bindings": []}],
    }
    body.update(overrides)
    return body


class TestResolution:
    def test_it_substitutes_the_one_placeholder_this_domain_owns(self):
        resolution = resolve_release(_archetype(), entity_type_id="artwork")
        assert resolution is not None
        assert resolution.body["entityTypeId"] == "artwork"
        assert resolution.variables == {"entity_type_id": "artwork"}
        assert resolution.unresolved == frozenset()

    def test_it_substitutes_inside_a_longer_string_the_way_the_engine_does(self):
        """A partial-vs-whole divergence here would put the diff back on the wrong side
        of the comparison it exists to make honest."""
        resolution = resolve_release(
            _archetype(header={"titleBinding": "${entity_type_id}_name"}),
            entity_type_id="artwork",
        )
        assert resolution is not None
        assert resolution.body["header"]["titleBinding"] == "artwork_name"

    def test_it_walks_lists_and_nested_objects(self):
        resolution = resolve_release(
            _archetype(
                sections=[{"id": "s", "style": {"label": "${entity_type_id}"}, "bindings": ["a"]}]
            ),
            entity_type_id="artwork",
        )
        assert resolution is not None
        assert resolution.body["sections"][0]["style"]["label"] == "artwork"

    def test_it_reports_a_placeholder_it_cannot_fill(self):
        resolution = resolve_release(
            _archetype(header={"titleBinding": "${title_field}"}), entity_type_id="artwork"
        )
        assert resolution is not None
        assert resolution.unresolved == frozenset({"title_field"})
        # And it does NOT invent a value for it.
        assert resolution.body["header"]["titleBinding"] == "${title_field}"

    def test_it_leaves_a_body_with_no_placeholders_untouched(self):
        body = _archetype(entityTypeId="person")
        resolution = resolve_release(body, entity_type_id="person")
        assert resolution is not None
        assert resolution.body == body
        assert resolution.variables == {}

    @pytest.mark.parametrize("unreadable", [None, "not a document", 7, []])
    def test_an_unreadable_body_resolves_to_nothing(self, unreadable):
        assert resolve_release(unreadable, entity_type_id="person") is None

    def test_scope_is_read_verbatim_and_a_missing_one_is_not_tenant(self):
        """A body that does not say is not a body this surface may assume about."""
        assert resolve_release(_archetype(), entity_type_id="x").is_tenant_scoped is True
        assert (
            resolve_release(_archetype(scope="platform"), entity_type_id="x").is_tenant_scoped
            is False
        )
        no_scope = _archetype()
        del no_scope["scope"]
        assert resolve_release(no_scope, entity_type_id="x").is_tenant_scoped is False


class TestRefinement:
    def test_a_tenant_scoped_release_with_no_placeholders_stays_available(self):
        decision = refine_decision(
            AVAILABLE, resolve_release(_archetype(entityTypeId="person"), entity_type_id="person")
        )
        assert decision.available is True
        assert decision.entry_id == "entity-view-archetype-media"
        assert decision.variables == {}

    def test_a_resolved_placeholder_rides_on_the_decision(self):
        """The client submits these with the import, so the document written is the
        document the diff was computed from."""
        decision = refine_decision(
            AVAILABLE, resolve_release(_archetype(), entity_type_id="artwork")
        )
        assert decision.available is True
        assert decision.variables == {"entity_type_id": "artwork"}

    def test_a_platform_scope_release_is_refused(self):
        decision = refine_decision(
            AVAILABLE, resolve_release(_archetype(scope="platform"), entity_type_id="person")
        )
        assert decision.available is False
        assert decision.reason_key == READOPT_REASON_PLATFORM_SCOPE_SOURCE
        # A refusal ships no usable target, exactly as the currency refusals do.
        assert decision.entry_id is None
        assert decision.version is None

    def test_an_unfillable_placeholder_is_refused(self):
        decision = refine_decision(
            AVAILABLE,
            resolve_release(
                _archetype(header={"titleBinding": "${title_field}"}), entity_type_id="a"
            ),
        )
        assert decision.available is False
        assert decision.reason_key == READOPT_REASON_VARIABLES_REQUIRED
        assert decision.entry_id is None

    def test_an_unreadable_release_is_refused_rather_than_offered_blind(self):
        decision = refine_decision(AVAILABLE, None)
        assert decision.available is False
        assert decision.reason_key == READOPT_REASON_RELEASE_UNREADABLE

    def test_an_already_refused_decision_keeps_its_own_reason(self):
        """The refusal ordering in ``readopt_decision`` names permanent obstacles before
        removable ones. Overwriting a reason here would re-order that specification from
        the outside — an admin told "the release is unreadable" would go looking for a
        catalog problem when the actual obstacle is their own draft."""
        refused = ReAdoptDecision(available=False, reason_key="draftInProgress")
        assert refine_decision(refused, None) is refused
        assert (
            refine_decision(
                refused, resolve_release(_archetype(scope="platform"), entity_type_id="x")
            ).reason_key
            == "draftInProgress"
        )
