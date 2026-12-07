"""Kind-aware endpoint constraints + kind-transition re-validation (pure domain).

The thing under test is the gap type-level endpoints cannot close: identity kind
is a FIELD, so both ends of a ``human_person → fictional_character`` link are
``person``, and ``source_types=["person"], target_types=["person"]`` also admits
``human_person → human_person``, which asserts nothing.

"""

import pytest
from domain.relationship_types import RelationshipType
from domain.relationships import (
    CONSTRAINT_SOURCE,
    CONSTRAINT_TARGET,
    InvalidEndpointError,
    KindConstraintViolationError,
    constraint_violations,
    endpoint_field_value,
    kind_transition_violations,
    validate_endpoint_constraints,
)

PORTRAYS = RelationshipType(
    id="portrays",
    display_name="Portrays",
    reverse_label="portrayedBy",
    source_types=["person"],
    target_types=["person"],
    endpoint_constraints={
        "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
        "target": {
            "entity_type_id": "person",
            "fields": {"identityKind": ["fictional_character", "animated_character"]},
        },
    },
)

SAME_AS = RelationshipType(
    id="sameAs",
    display_name="Same As",
    reverse_label="sameAs",
    source_types=["person"],
    target_types=["person"],
    endpoint_constraints={},
)


def _person(entity_id: str, kind: str | None = None, **extra) -> dict:
    item = {"entity_id": entity_id, "entity_type_id": "person", **extra}
    if kind is not None:
        item["identity_kind"] = kind
    return item


class TestEndpointFieldValue:
    def test_reads_the_snake_case_column(self):
        assert endpoint_field_value(_person("e1", "human_person"), "identityKind") == "human_person"

    def test_reads_a_camel_case_key_when_that_is_what_is_stored(self):
        assert endpoint_field_value({"identityKind": "human_person"}, "identityKind") == (
            "human_person"
        )

    def test_falls_back_to_metadata_for_tenant_declared_fields(self):
        item = {"entity_id": "e1", "metadata": {"franchise": "marvel"}}
        assert endpoint_field_value(item, "franchise") == "marvel"

    def test_top_level_wins_over_metadata(self):
        item = {"identity_kind": "human_person", "metadata": {"identityKind": "animated_character"}}
        assert endpoint_field_value(item, "identityKind") == "human_person"

    def test_absent_field_is_none_not_a_default(self):
        # None can never be a member of a non-empty string value list, so an
        # unset discriminator FAILS its constraint. That is the safe direction:
        # `portrays` must not accept an identity whose kind was never established.
        assert endpoint_field_value(_person("e1"), "identityKind") is None


class TestValidateEndpointConstraints:
    def test_human_portraying_a_fictional_character_is_allowed(self):
        validate_endpoint_constraints(
            PORTRAYS,
            source=_person("actor", "human_person"),
            target=_person("character", "fictional_character"),
        )

    def test_human_portraying_an_animated_character_is_allowed(self):
        # A voice actor portrays an animated character; keeping both character
        # kinds in one value list is why the constraint is a SET.
        validate_endpoint_constraints(
            PORTRAYS,
            source=_person("voice", "human_person"),
            target=_person("bluey", "animated_character"),
        )

    def test_human_to_human_is_refused_although_both_types_are_person(self):
        # The whole reason the mechanism exists: type-level endpoints pass here.
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoint_constraints(
                PORTRAYS,
                source=_person("a", "human_person"),
                target=_person("b", "human_person"),
            )
        assert exc.value.error_code == "SCHEMA-023"
        assert "target" in str(exc.value)

    def test_character_cannot_be_the_portrayer(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoint_constraints(
                PORTRAYS,
                source=_person("character", "fictional_character"),
                target=_person("other", "fictional_character"),
            )
        assert "source" in str(exc.value)

    def test_unknown_recurring_identity_cannot_portray(self):
        with pytest.raises(InvalidEndpointError):
            validate_endpoint_constraints(
                PORTRAYS,
                source=_person("cluster", "unknown_recurring_identity"),
                target=_person("character", "fictional_character"),
            )

    def test_missing_kind_is_refused_rather_than_waved_through(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoint_constraints(
                PORTRAYS,
                source=_person("nokind"),
                target=_person("character", "fictional_character"),
            )
        assert "None" in str(exc.value)

    def test_error_names_the_field_the_value_and_the_allowed_set(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoint_constraints(
                PORTRAYS,
                source=_person("a", "human_person"),
                target=_person("b", "human_person"),
            )
        message = str(exc.value)
        assert "identityKind" in message
        assert "human_person" in message
        assert "fictional_character" in message

    def test_a_contract_with_no_constraints_accepts_any_kind_pairing(self):
        # sameAs is kind-agnostic BY DESIGN — merge lineage collapses an unknown
        # onto a named human, two unknowns onto each other, duplicate characters.
        # A kind constraint here would refuse exactly what resolution produces.
        for source_kind, target_kind in (
            ("unknown_recurring_identity", "human_person"),
            ("unknown_recurring_identity", "unknown_recurring_identity"),
            ("fictional_character", "fictional_character"),
            (None, None),
        ):
            validate_endpoint_constraints(
                SAME_AS,
                source=_person("a", source_kind),
                target=_person("b", target_kind),
            )


class TestConstraintViolations:
    def test_returns_empty_for_a_satisfied_endpoint(self):
        assert (
            constraint_violations(PORTRAYS, CONSTRAINT_SOURCE, _person("a", "human_person")) == []
        )

    def test_reports_field_actual_and_allowed(self):
        violations = constraint_violations(
            PORTRAYS, CONSTRAINT_TARGET, _person("a", "human_person")
        )
        assert violations == [
            ("identityKind", "human_person", ["fictional_character", "animated_character"])
        ]

    def test_reports_every_failing_field_not_only_the_first(self):
        multi = RelationshipType(
            id="x",
            display_name="X",
            endpoint_constraints={
                "source": {
                    "fields": {"identityKind": ["human_person"], "tier": ["a"]},
                }
            },
        )
        violations = constraint_violations(
            multi, CONSTRAINT_SOURCE, _person("e", "fictional_character", tier="b")
        )
        assert {field for field, _, _ in violations} == {"identityKind", "tier"}

    def test_an_unconstrained_endpoint_of_a_constrained_contract_passes(self):
        source_only = RelationshipType(
            id="x",
            display_name="X",
            endpoint_constraints={"source": {"fields": {"identityKind": ["human_person"]}}},
        )
        assert constraint_violations(source_only, CONSTRAINT_TARGET, _person("t")) == []


class TestKindTransitionViolations:
    CONTRACTS = {"portrays": PORTRAYS, "sameAs": SAME_AS}

    @staticmethod
    def _edge(rel_id: str, rel_type: str, source_id: str, target_id: str) -> dict:
        return {
            "relationship_id": rel_id,
            "relationship_type": rel_type,
            "source_id": source_id,
            "target_id": target_id,
        }

    def test_demoting_a_portrayer_is_reported(self):
        # The actor is the SOURCE of a portrays edge; making them a character
        # breaks the source constraint, and link-time enforcement would never
        # notice because it ran at link time.
        violations = kind_transition_violations(
            "actor",
            _person("actor", "fictional_character"),
            [self._edge("rel-1", "portrays", "actor", "character")],
            self.CONTRACTS,
        )
        assert len(violations) == 1
        assert violations[0]["relationship_id"] == "rel-1"
        assert violations[0]["role"] == CONSTRAINT_SOURCE
        assert violations[0]["field"] == "identityKind"

    def test_promoting_a_character_to_human_breaks_its_incoming_edge(self):
        # The entity is the TARGET here, so the TARGET constraint is the one
        # checked — deriving the role from source_id is what makes that work.
        violations = kind_transition_violations(
            "character",
            _person("character", "human_person"),
            [self._edge("rel-1", "portrays", "actor", "character")],
            self.CONTRACTS,
        )
        assert len(violations) == 1
        assert violations[0]["role"] == CONSTRAINT_TARGET

    def test_a_compatible_transition_reports_nothing(self):
        # fictional_character → animated_character keeps satisfying the target
        # constraint, so a legitimate reclassification is not blocked.
        assert (
            kind_transition_violations(
                "character",
                _person("character", "animated_character"),
                [self._edge("rel-1", "portrays", "actor", "character")],
                self.CONTRACTS,
            )
            == []
        )

    def test_unconstrained_relationships_never_block_a_transition(self):
        assert (
            kind_transition_violations(
                "a",
                _person("a", "human_person"),
                [self._edge("rel-1", "sameAs", "a", "b"), self._edge("rel-2", "sameAs", "b", "a")],
                self.CONTRACTS,
            )
            == []
        )

    def test_an_unprojected_contract_is_skipped_not_treated_as_a_violation(self):
        # A missing RELTYPE# row means the catalog projection is lagging. Refusing
        # a promotion for that would make an infrastructure delay look like a data
        # problem, and the operator has no way to act on it.
        assert (
            kind_transition_violations(
                "actor",
                _person("actor", "fictional_character"),
                [self._edge("rel-1", "unprojectedType", "actor", "x")],
                self.CONTRACTS,
            )
            == []
        )

    def test_the_dual_rows_of_one_edge_are_reported_once(self):
        # REL# and RELIN# are two rows for one relationship; a self-referential
        # scan would otherwise double-report.
        violations = kind_transition_violations(
            "actor",
            _person("actor", "fictional_character"),
            [
                self._edge("rel-1", "portrays", "actor", "character"),
                self._edge("rel-1", "portrays", "actor", "character"),
            ],
            self.CONTRACTS,
        )
        assert len(violations) == 1

    def test_every_offending_edge_is_reported_not_just_the_first(self):
        # The route must tell the caller ALL the links to unlink; reporting one at
        # a time would make a five-edge fix five round trips.
        violations = kind_transition_violations(
            "actor",
            _person("actor", "fictional_character"),
            [
                self._edge("rel-1", "portrays", "actor", "c1"),
                self._edge("rel-2", "portrays", "actor", "c2"),
                self._edge("rel-3", "sameAs", "actor", "c3"),
            ],
            self.CONTRACTS,
        )
        assert {v["relationship_id"] for v in violations} == {"rel-1", "rel-2"}

    def test_no_relationships_means_no_violations(self):
        assert (
            kind_transition_violations("a", _person("a", "human_person"), [], self.CONTRACTS) == []
        )


class TestKindConstraintViolationError:
    def test_carries_its_own_wire_code_distinct_from_schema_023(self):
        # SCHEMA-023 answers "this link is not allowed"; this answers "this entity
        # may not change". Same status, different remedy — the caller unlinks.
        error = KindConstraintViolationError("nope", relationship_ids=["rel-1", "rel-2"])
        assert error.error_code == "ENT_KIND_CONSTRAINT_VIOLATION"
        assert error.relationship_ids == ["rel-1", "rel-2"]

    def test_defaults_to_an_empty_id_list(self):
        assert KindConstraintViolationError("nope").relationship_ids == []
