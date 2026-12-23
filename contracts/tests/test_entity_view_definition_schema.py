"""The entity-view definition DOCUMENT schema, held in the package that owns it.

A review asked why the contracts suite stayed at 96 while this
story relaxed a published contract. The answer is that the entity-view definition
schema was in **neither** registry: ``conftest.EVENT_CONTRACTS`` enumerates event
envelopes, and `test_schema_validation.py` enforces properties that are correct for
events and wrong for this file — chiefly *open content* (``additionalProperties:
false`` forbidden, unknown fields must pass). A definition document is the opposite
kind of contract: it is a request body, it is closed on purpose, and an unknown
property is an authoring mistake that should be refused while the author is present.

So it gets its own file rather than a row in the event registry.

What is pinned here is the thing that change made — ``placement`` — and it is
pinned as an **exhaustive case analysis** rather than a couple of happy paths,
because the property that matters is `oneOf`'s *exactly one*. The two branches are
only safely disjoint while their `additionalProperties: false` property sets do not
overlap; a future editor adding `rail` to the second branch, or dropping
``minProperties``, breaks exactly-one in a way no positive example would reveal.

The backend keeps a byte-identical copy at
``backend/src/entities/domain/view_definition_schema.json`` (the Lambda cannot read
this directory). That identity is asserted here too: it is the one property that
makes "the contract" a single thing.

"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

_REPO = Path(__file__).resolve().parents[2]
_CONTRACT = _REPO / "contracts" / "entity-view-definition" / "view-definition.schema.json"
_BACKEND_COPY = _REPO / "backend" / "src" / "entities" / "domain" / "view_definition_schema.json"


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads(_CONTRACT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def validator(schema: dict) -> Draft202012Validator:
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _definition(**over) -> dict:
    """A minimal well-formed definition, so a placement case is the only variable."""
    body = {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "arrangement": "stacked",
        "sections": [],
    }
    body.update(over)
    return body


def _with_placement(placement) -> dict:
    section = {"id": "sec-1", "component": "metadata-table"}
    if placement is not None:
        section["placement"] = placement
    return _definition(sections=[section])


class TestTheContractIsOneThing:
    def test_the_backend_copy_is_byte_identical(self):
        """Two files, one contract. The Lambda cannot read ``contracts/``, so the
        copy exists — and a copy that can drift is two contracts wearing one name.
        """
        assert _CONTRACT.read_bytes() == _BACKEND_COPY.read_bytes(), (
            "contracts/entity-view-definition/view-definition.schema.json and "
            "backend/src/entities/domain/view_definition_schema.json have diverged: "
            f"{hashlib.sha256(_CONTRACT.read_bytes()).hexdigest()[:12]} vs "
            f"{hashlib.sha256(_BACKEND_COPY.read_bytes()).hexdigest()[:12]}"
        )

    def test_it_is_valid_draft_2020_12(self, schema):
        Draft202012Validator.check_schema(schema)

    def test_it_is_closed_content_unlike_an_event_envelope(self, schema):
        """Stated so the difference from `test_schema_validation.py` is deliberate
        rather than an oversight: events are open, a request document is closed."""
        assert schema["additionalProperties"] is False
        assert schema["$defs"]["section"]["additionalProperties"] is False


class TestThePlacementBranchesAreStructurallyDisjoint:
    """Why ``oneOf`` is safe here, asserted rather than reasoned.

    Exactly-one holds because the branches' allowed property sets do not intersect
    and both refuse the empty object. Both halves are load-bearing, and neither is
    visible from a positive example.
    """

    @staticmethod
    def _branches(schema: dict) -> tuple[dict, dict]:
        placement = schema["$defs"]["section"]["properties"]["placement"]
        rail, group = placement["oneOf"]
        return rail, group

    def test_the_allowed_property_sets_do_not_overlap(self, schema):
        rail, group = self._branches(schema)
        assert set(rail["properties"]) == {"rail"}
        assert set(group["properties"]) == {"group", "zone", "span"}
        assert set(rail["properties"]).isdisjoint(group["properties"])

    def test_both_branches_are_closed(self, schema):
        """This is what makes the disjointness bite: without it, ``{"rail": true,
        "zone": "b"}`` would match the second branch as well as the first."""
        rail, group = self._branches(schema)
        assert rail["additionalProperties"] is False
        assert group["additionalProperties"] is False

    def test_neither_branch_admits_the_empty_object(self, schema):
        """The relaxation dropped ``group`` from the second branch's ``required``. The
        thing that kept ``{}`` invalid afterwards is ``minProperties: 1`` — if it is
        ever removed, an empty placement silently becomes 'zone a'."""
        rail, group = self._branches(schema)
        assert rail["required"] == ["rail"]
        assert "required" not in group or not group["required"]
        assert group["minProperties"] == 1


class TestPlacementCases:
    """The exhaustive case analysis. ``id`` names what each case means."""

    @pytest.mark.parametrize(
        "placement",
        [
            pytest.param(None, id="absent-placement-is-legal"),
            pytest.param({"rail": True}, id="rail"),
            pytest.param({"group": "g1"}, id="group-only"),
            pytest.param({"group": "g1", "zone": "b"}, id="group-and-zone"),
            pytest.param({"group": "g1", "zone": "a", "span": 2}, id="group-zone-span"),
            # The four the relaxation unlocked — DESIGN's groupless Location composition.
            pytest.param({"zone": "a"}, id="groupless-zone-a"),
            pytest.param({"zone": "b"}, id="groupless-zone-b"),
            pytest.param({"span": 2}, id="groupless-span"),
            pytest.param({"zone": "b", "span": 1}, id="groupless-zone-and-span"),
            # The third column and the three-wide span the column presets added. Whether a
            # region's preset can honour them is a semantic question (ENTITYVIEW-048), so
            # the structural stage accepts both everywhere.
            pytest.param({"zone": "c"}, id="third-zone"),
            pytest.param({"span": 3}, id="three-wide-span"),
            pytest.param({"group": "g1", "zone": "c", "span": 3}, id="group-third-zone-wide"),
        ],
    )
    def test_accepted(self, validator, placement):
        assert list(validator.iter_errors(_with_placement(placement))) == []

    @pytest.mark.parametrize(
        "placement",
        [
            pytest.param({}, id="empty-object-matches-neither-branch"),
            pytest.param({"rail": False}, id="rail-must-be-const-true"),
            pytest.param({"rail": True, "zone": "b"}, id="rail-and-zone-matches-neither"),
            pytest.param({"rail": True, "group": "g1"}, id="rail-and-group-matches-neither"),
            pytest.param({"zone": "d"}, id="zone-outside-the-enum"),
            pytest.param({"zone": "A"}, id="zone-is-case-sensitive"),
            pytest.param({"span": 4}, id="span-outside-the-preset"),
            pytest.param({"span": 0}, id="span-below-the-preset"),
            pytest.param({"span": 1.5}, id="span-must-be-an-integer"),
            pytest.param({"group": ""}, id="group-must-be-non-empty"),
            pytest.param({"zone": "b", "unknown": 1}, id="unknown-property-is-refused"),
        ],
    )
    def test_refused(self, validator, placement):
        assert list(validator.iter_errors(_with_placement(placement))) != []

    def test_a_groupless_zone_is_refused_by_the_pre_1_16_schema(self, schema):
        """The regression guard, stated as the inverse.

        Re-adding ``required: ["group"]`` is the one edit that would silently make
        DESIGN's Location composition inexpressible again — and it would break no
        other row, since every other accepted case names a group or a rail. So this
        reconstructs the old branch and asserts it refuses what the new one allows.
        """
        old = json.loads(json.dumps(schema))
        branch = old["$defs"]["section"]["properties"]["placement"]["oneOf"][1]
        branch["required"] = ["group"]
        branch.pop("minProperties", None)
        errors = list(Draft202012Validator(old).iter_errors(_with_placement({"zone": "b"})))
        assert errors != [], (
            "the pre-1.16 branch should refuse a groupless zone — if this passes, the "
            "relaxation is not what makes DESIGN's Location composition authorable and "
            "the change needs re-deriving"
        )


class TestTheActionSlotArrayIsBounded:
    """`actions` is capped, and the cap is a runtime cost decision.

    The context summary resolves every DISTINCT bound `workflowId` against the deletion
    projection on each page open. Uncapped, that made the page-open cost a function of how
    many slots an author added — the same cost shape `has_any_live_workflow` explicitly
    refuses. The cap is structural rather than a semantic rule so it is enforced by the
    envelope validator on every write path, including template import.
    """

    def _slot(self, index: int) -> dict:
        return {
            "placement": "header",
            "actionType": "workflow-trigger",
            "workflowId": f"wf-{index}",
        }

    def test_the_cap_is_declared(self, schema: dict):
        assert schema["properties"]["actions"]["maxItems"] == 60

    def test_sixty_slots_are_accepted(self, validator: Draft202012Validator):
        body = _definition(actions=[self._slot(n) for n in range(60)])
        assert not list(validator.iter_errors(body))

    def test_sixty_one_slots_are_refused(self, validator: Draft202012Validator):
        body = _definition(actions=[self._slot(n) for n in range(61)])
        assert list(validator.iter_errors(body)), "expected a maxItems violation at 61"

    def test_an_empty_array_is_still_legal(self, validator: Draft202012Validator):
        """Every shipped platform entity-view body carries `actions: []`."""
        assert not list(validator.iter_errors(_definition(actions=[])))

    def test_the_cap_leaves_room_for_the_visible_section_budget(self, schema: dict):
        """A sanity relation, not a coincidence.

        The publish gate allows 30 visible sections and each can hold at most one `section`,
        one `row` and one `selection` slot before the placements repeat, so 60 is already
        past the point an author could reach by placing one of each — and it is under the
        100-key `BatchGetItem` limit, so the bounded read stays a single round trip.
        """
        assert schema["properties"]["actions"]["maxItems"] <= 100
        assert schema["properties"]["actions"]["maxItems"] >= 30
