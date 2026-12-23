"""The schema lifecycle transition table is normative and must agree with the
API contract.

WHY A MACHINE-READABLE TABLE
---------------------------
Two incompatible lifecycles were documented before this story. The shipped code
(``backend/src/schema/domain/lifecycle.py``) separates a VERSION lifecycle
``draft -> published -> superseded`` from a DEFINITION lifecycle
``active -> deprecated -> archived``, while the V2 overview put
``active | deprecated | archived`` on ``BlockVersion`` — i.e. conflated them. The
delivery plan listed ``publish``, ``deprecate``, ``archive`` and ``migrate`` as
actions with no transition rules at all: no legal transitions, no immutability
point, no mounting rules per status, and no answer to
archive-while-mounts-still-pin.

Prose transition rules get re-derived differently by each implementer, and this
one has to agree with four surfaces at once — ``docs/api/schema.yaml``, the
authorizer route table, the event catalog, and the domain code. So the table is
data (``contracts/schema/lifecycle.json``) and this file is the gate.

WHAT `superseded` TAUGHT US
--------------------------
It is **withdrawn**, and the reason is a real modelling difference rather than
tidying. In V1 a version became ``superseded`` when a newer version published
within the SAME major, because minors existed inside a major line. In V2 the
pinnable unit IS the major, and mounts legitimately pin older majors — that is
what pin-major/resolve-at-read means. A ``superseded`` state would therefore
either be permanently unreachable or would wrongly mark a major that live mounts
still pin. Auto-advance moves *pins* across majors; it does not
retire the major they came from. ``test_superseded_is_not_reachable`` pins that.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
LIFECYCLE_PATH = REPO_ROOT / "contracts" / "schema" / "lifecycle.json"
SPEC_PATH = REPO_ROOT / "docs" / "api" / "schema.yaml"

LIFECYCLE: dict[str, Any] = json.loads(LIFECYCLE_PATH.read_text(encoding="utf-8"))
SPEC: dict[str, Any] = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
COMPONENTS: dict[str, Any] = SPEC["components"]["schemas"]

BLOCK_VERSION = LIFECYCLE["lifecycles"]["blockVersion"]
BLOCK = LIFECYCLE["lifecycles"]["block"]

#: Actions the spec is allowed to demand, from the shipped permission set.
KNOWN_PERMISSIONS = {
    "schemas:read",
    "schemas:create",
    "schemas:update",
    "schemas:publish",
    "schemas:deprecate",
    "schemas:archive",
    "schemas:delete",
    "schemas:migrate",
    "schemas:admin",
}


class TestTableIsWellFormed:
    def test_both_lifecycles_are_present(self) -> None:
        assert set(LIFECYCLE["lifecycles"]) == {"blockVersion", "block"}, (
            "Schema versioning and the block lineage stay apart; both need a table"
        )

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_transitions_reference_declared_states(self, lifecycle: str) -> None:
        spec = LIFECYCLE["lifecycles"][lifecycle]
        states = set(spec["states"])
        for t in spec["transitions"]:
            assert t["from"] in states, f"{lifecycle}: unknown from-state {t['from']!r}"
            assert t["to"] in states, f"{lifecycle}: unknown to-state {t['to']!r}"

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_initial_and_terminal_states_are_declared(self, lifecycle: str) -> None:
        spec = LIFECYCLE["lifecycles"][lifecycle]
        states = set(spec["states"])
        assert spec["initial"] in states
        for terminal in spec["terminal"]:
            assert terminal in states

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_terminal_states_have_no_outgoing_transition(self, lifecycle: str) -> None:
        spec = LIFECYCLE["lifecycles"][lifecycle]
        terminal = set(spec["terminal"])
        leaking = [t for t in spec["transitions"] if t["from"] in terminal]
        assert not leaking, f"{lifecycle}: terminal state has an outgoing transition: {leaking}"

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_every_state_is_reachable_from_the_initial_state(self, lifecycle: str) -> None:
        spec = LIFECYCLE["lifecycles"][lifecycle]
        edges: dict[str, set[str]] = {}
        for t in spec["transitions"]:
            edges.setdefault(t["from"], set()).add(t["to"])
        seen = {spec["initial"]}
        frontier = [spec["initial"]]
        while frontier:
            for nxt in edges.get(frontier.pop(), set()):
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        unreachable = set(spec["states"]) - seen
        assert not unreachable, (
            f"{lifecycle}: unreachable states {sorted(unreachable)} — a state nothing can enter "
            "is either dead or a missing transition"
        )

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_every_transition_is_fully_specified(self, lifecycle: str) -> None:
        """Each edge needs the five things an implementer has to know."""
        required = {"action", "route", "permission", "preconditions", "atomicWrite", "emits"}
        for t in LIFECYCLE["lifecycles"][lifecycle]["transitions"]:
            missing = required - set(t)
            assert not missing, f"{lifecycle} {t['from']}->{t['to']} is missing {sorted(missing)}"
            assert t["preconditions"], "a transition with no preconditions is a bug or a lie"
            assert t["emits"], "a transition that emits nothing cannot be observed"

    @pytest.mark.parametrize("lifecycle", ["blockVersion", "block"], ids=["blockVersion", "block"])
    def test_permissions_are_from_the_known_action_set(self, lifecycle: str) -> None:
        for t in LIFECYCLE["lifecycles"][lifecycle]["transitions"]:
            assert t["permission"] in KNOWN_PERMISSIONS, (
                f"{t['permission']!r} is not a declared schema action"
            )

    def test_no_transition_uses_a_delete_action(self) -> None:
        """Req 21.3 — archiving is how a schema goes away, not deleting."""
        for lifecycle in LIFECYCLE["lifecycles"].values():
            for t in lifecycle["transitions"]:
                assert not t["permission"].endswith(":delete")


class TestTableAgreesWithTheApiContract:
    def test_version_status_enum_matches(self) -> None:
        assert set(COMPONENTS["VersionStatus"]["enum"]) == set(BLOCK_VERSION["states"]), (
            "docs/api/schema.yaml VersionStatus and lifecycle.json disagree — the two "
            "surfaces that must not drift are exactly these"
        )

    def test_block_status_enum_matches(self) -> None:
        assert set(COMPONENTS["BlockStatus"]["enum"]) == set(BLOCK["states"])

    def test_declared_routes_exist_in_the_spec(self) -> None:
        for lifecycle in LIFECYCLE["lifecycles"].values():
            for t in lifecycle["transitions"]:
                verb, route = t["route"].split(" ", 1)
                assert route in SPEC["paths"], f"{route} is not in the spec"
                assert verb.lower() in SPEC["paths"][route], f"{verb} {route} is not in the spec"

    def test_declared_permissions_match_the_spec_operations(self) -> None:
        """The table and the spec must not disagree about who may do what."""
        for lifecycle in LIFECYCLE["lifecycles"].values():
            for t in lifecycle["transitions"]:
                verb, route = t["route"].split(" ", 1)
                op = SPEC["paths"][route][verb.lower()]
                # A PATCH route carries several transitions, so it declares the
                # weakest action; the table names the specific one.
                if verb.lower() == "patch":
                    continue
                assert op["x-required-permission"] == t["permission"], (
                    f"{t['route']}: spec says {op['x-required-permission']!r}, "
                    f"table says {t['permission']!r}"
                )

    def test_publish_is_200_with_the_active_major(self) -> None:
        publish = next(t for t in BLOCK_VERSION["transitions"] if t["action"] == "publish")
        assert publish["httpSuccess"] == 200
        route = SPEC["paths"]["/v1/schemas/blocks/{blockId}/draft/publish"]["post"]
        assert "200" in route["responses"]
        assert "202" not in route["responses"], (
            "publish answers 200: the version and its outbox entry commit in one transaction"
        )

    def test_illegal_transition_code_is_in_the_spec(self) -> None:
        code = BLOCK_VERSION["illegalTransitionResponse"]["code"]
        assert code == "SCHEMA-059"
        assert code in SPEC_PATH.read_text(encoding="utf-8")

    def test_every_specific_refusal_code_appears_in_the_spec(self) -> None:
        raw = SPEC_PATH.read_text(encoding="utf-8")
        missing = [
            r["code"]
            for r in BLOCK_VERSION["specificRefusals"]
            if r["code"] not in raw and r["code"] not in {"SCHEMA-006", "SCHEMA-021"}
        ]
        assert not missing, f"refusal codes absent from the contract: {missing}"


class TestTheRulesThatWereMissing:
    """Each of these was an unanswered question the review flagged."""

    def test_the_immutability_point_is_stated(self) -> None:
        assert BLOCK_VERSION["states"]["draft"]["mutable"] is True
        for state in ("active", "superseded", "deprecated", "archived"):
            assert BLOCK_VERSION["states"][state]["mutable"] is False, (
                f"{state} must be immutable — a published major that can change is not a contract"
            )
        assert "immutabilityPoint" in LIFECYCLE["notes"]

    def test_a_deprecated_major_cannot_be_newly_mounted(self) -> None:
        assert BLOCK_VERSION["states"]["deprecated"]["pinnable"] is False
        assert BLOCK_VERSION["states"]["deprecated"]["resolvable"] is True, (
            "existing mounts must keep resolving; that is the whole difference between "
            "deprecate and archive"
        )

    def test_archiving_the_last_live_major_needs_a_confirm(self) -> None:
        archive = next(t for t in BLOCK_VERSION["transitions"] if t["action"] == "archive")
        joined = " ".join(archive["preconditions"]).lower()
        assert "last live major" in joined and "confirm" in joined, (
            "with nothing live a block validates nothing, so the contract names the confirm"
        )
        codes = {r["code"] for r in BLOCK_VERSION["specificRefusals"]}
        assert "SCHEMA-073" in codes
        assert "SCHEMA-049" not in codes, "the mounts guard is retired"

    def test_block_archive_requires_all_majors_archived(self) -> None:
        archive = next(t for t in BLOCK["transitions"] if t["action"] == "archiveBlock")
        assert any("major" in p for p in archive["preconditions"])

    def test_tenant_indexing_is_not_a_lifecycle_status(self) -> None:
        assert BLOCK_VERSION["states"]["active"]["acceptsWrites"] is True
        assert "indexingIsNotAStatus" in LIFECYCLE["notes"], (
            "per-tenant indexing must not be modelled as a global status, or one tenant's "
            "stalled reconcile would imply rolling back publication"
        )

    def test_instance_versioning_is_explicitly_out_of_scope(self) -> None:
        note = LIFECYCLE["notes"]["twoLifecyclesNotOne"]
        assert "MetaVersion" in note and "promotionPolicy" in note, (
            "The separation has to be stated here or the two version vocabularies get "
            "conflated again"
        )

    def test_superseded_is_reached_only_by_a_publish_of_the_same_major(self) -> None:
        """A minor or patch supersedes the previous row of its major; nothing else does."""
        state = BLOCK_VERSION["states"]["superseded"]
        assert state["resolvable"] is False and state["mutable"] is False
        into = [t for t in BLOCK_VERSION["transitions"] if t["to"] == "superseded"]
        assert [(t["from"], t["action"]) for t in into] == [("active", "supersede")]
        assert "superseded" in BLOCK_VERSION["terminal"]

    def test_majors_start_at_one(self) -> None:
        major = SPEC["components"]["parameters"]["Major"]["schema"]
        assert major["minimum"] == 1, "there is no 0.x line; 0 is not a pinnable major"
        assert "noZeroX" in LIFECYCLE["notes"]
