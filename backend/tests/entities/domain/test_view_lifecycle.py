"""Pure-domain tests for the view lifecycle rules.

Pins the publish arithmetic (next version = numeric max + 1, never SK string
order), the immutable VERSION row shape (body verbatim, publish provenance,
draft editors trail, generation provenance + lineage passthrough), the ACTIVE
snapshot shape, supersede detection, and the lifecycle event factory's two
load-bearing behaviors: ``None`` fields are DROPPED (key presence is the
signal) and ``superseded_author`` is suppressed for SYSTEM-partition writes.

"""

from dataclasses import asdict

import pytest
from domain.events import make_view_lifecycle_event
from domain.view_definitions import (
    GENERATION_PROVENANCE_BLANK,
    ROW_KIND_ACTIVE,
    ROW_KIND_VERSION,
    build_active_row,
    build_draft_row,
    build_version_row,
    detect_superseded_version,
    next_version_number,
    version_prefix,
    version_sk,
)

_NOW = "2026-08-09T12:00:00Z"


def _definition(**overrides) -> dict:
    definition = {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "sections": [{"id": "sec-1", "component": "metadata-table"}],
    }
    definition.update(overrides)
    return definition


def _draft(**kwargs) -> dict:
    defaults = {
        "entity_type_id": "person",
        "scope": "tenant",
        "definition": _definition(),
        "revision": 3,
        "actor": "editor-1",
        "now": _NOW,
        "created_by": "author-1",
        "created_at": "2026-08-01T00:00:00Z",
    }
    defaults.update(kwargs)
    return build_draft_row(**defaults)


class TestNextVersionNumber:
    def test_first_publish_is_version_1(self):
        assert next_version_number([]) == 1

    def test_max_plus_one(self):
        assert next_version_number([1, 2, 3]) == 4

    def test_numeric_not_lexicographic(self):
        """VERSION#10 sorts before VERSION#2 as a string — the rule is numeric."""
        assert next_version_number([1, 2, 10]) == 11

    def test_gaps_do_not_refill(self):
        """A gap (e.g. from a recompute skip) is never reused — versions only grow."""
        assert next_version_number([1, 5]) == 6


class TestBuildVersionRow:
    def test_shape_and_publish_provenance(self):
        row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=4,
            actor="publisher-1",
            now=_NOW,
            draft_row=_draft(),
        )

        assert row["SK"] == version_sk("person", 4) == "VIEW#person#VERSION#4"
        assert row["row_kind"] == ROW_KIND_VERSION
        assert row["version"] == 4
        assert row["definition"] == _definition()  # body verbatim
        assert row["schema_version"] == "1"
        # This row's own provenance = the publish actor/instant (the supersede
        # notification names this author).
        assert row["created_by"] == "publisher-1"
        assert row["created_at"] == _NOW

    def test_editors_trail_from_draft_deduped(self):
        row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="publisher-1",
            now=_NOW,
            draft_row=_draft(created_by="author-1", actor="editor-2"),
        )
        assert row["editors"] == ["author-1", "editor-2"]

        solo = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="publisher-1",
            now=_NOW,
            draft_row=_draft(created_by="author-1", actor="author-1"),
        )
        assert solo["editors"] == ["author-1"]

    def test_generation_provenance_defaults_to_blank(self):
        """Every non-generated draft has no provenance — the version row records blank."""
        row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="p",
            now=_NOW,
            draft_row=_draft(),
        )
        assert row["generation_provenance"] == GENERATION_PROVENANCE_BLANK

    def test_generation_provenance_and_lineage_pass_through(self):
        draft = _draft()
        draft["generation_provenance"] = "template"
        draft["source_template"] = "tpl-episodic"
        draft["source_version"] = "2.1.0"

        row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="p",
            now=_NOW,
            draft_row=draft,
        )

        assert row["generation_provenance"] == "template"
        assert row["source_template"] == "tpl-episodic"
        assert row["source_version"] == "2.1.0"

    def test_absent_lineage_keys_stay_absent(self):
        """Locally authored = no lineage keys at all (absence is the signal)."""
        row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="p",
            now=_NOW,
            draft_row=_draft(),
        )
        assert "source_template" not in row
        assert "source_version" not in row


class TestBuildActiveRow:
    def test_snapshot_embed_and_pointer_shape(self):
        row = build_active_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=4,
            published_by="publisher-1",
            published_at=_NOW,
        )

        assert row["SK"] == "VIEW#person#ACTIVE"
        assert row["row_kind"] == ROW_KIND_ACTIVE
        assert row["version"] == 4
        assert row["definition"] == _definition()  # embedded snapshot
        assert row["schema_version"] == "1"
        assert row["published_by"] == "publisher-1"
        assert row["published_at"] == _NOW


class TestDetectSupersededVersion:
    def test_no_prior_active_is_none(self):
        assert detect_superseded_version(None) is None
        assert detect_superseded_version({}) is None

    def test_prior_active_yields_its_version(self):
        assert detect_superseded_version({"version": 3}) == 3

    def test_prior_active_without_version_is_none(self):
        assert detect_superseded_version({"row_kind": "ACTIVE"}) is None


class TestVersionPrefix:
    def test_prefix_matches_only_version_rows(self):
        assert version_prefix("person") == "VIEW#person#VERSION#"
        assert version_sk("person", 2).startswith(version_prefix("person"))
        for other in ("VIEW#person#DRAFT", "VIEW#person#ACTIVE", "VIEW#person#FLAGS"):
            assert not other.startswith(version_prefix("person"))


class TestMakeViewLifecycleEvent:
    def test_published_routing_and_detail(self):
        event = make_view_lifecycle_event(
            "published",
            tenant_id="tenant-a",
            entity_type_id="person",
            scope="tenant",
            version=2,
            performed_by="user-1",
            superseded_version=1,
            superseded_author="user-0",
        )

        assert event.source == "media-lake.entities"
        assert event.detail_type == "EntityViewPublished"
        detail = asdict(event)
        assert detail["tenant_id"] == "tenant-a"
        assert detail["entity_type_id"] == "person"
        assert detail["scope"] == "tenant"
        assert detail["version"] == 2
        assert detail["performed_by"] == "user-1"
        assert detail["superseded_version"] == 1
        assert detail["superseded_author"] == "user-0"

    @pytest.mark.parametrize(
        "kind,detail_type",
        [
            ("published", "EntityViewPublished"),
            ("archived", "EntityViewArchived"),
            ("rolled_back", "EntityViewRolledBack"),
        ],
    )
    def test_detail_types_come_from_the_registry(self, kind, detail_type):
        event = make_view_lifecycle_event(
            kind,
            tenant_id="tenant-a",
            entity_type_id="person",
            scope="tenant",
            version=1,
            performed_by="user-1",
        )
        assert event.detail_type == detail_type
        assert event.source == "media-lake.entities"

    def test_none_supersede_fields_are_dropped_not_nulled(self):
        """Key PRESENCE is the supersede signal — no null keys on the bus."""
        event = make_view_lifecycle_event(
            "published",
            tenant_id="tenant-a",
            entity_type_id="person",
            scope="tenant",
            version=1,
            performed_by="user-1",
        )
        detail = asdict(event)
        assert "superseded_version" not in detail
        assert "superseded_author" not in detail

    def test_system_partition_suppresses_superseded_author(self):
        """Hydration publishes never page anyone."""
        event = make_view_lifecycle_event(
            "published",
            tenant_id="SYSTEM",
            entity_type_id="person",
            scope="platform",
            version=2,
            performed_by="service:system-installer",
            superseded_version=1,
            superseded_author="system-installer",
        )
        detail = asdict(event)
        assert detail["superseded_version"] == 1  # the identifier still rides
        assert "superseded_author" not in detail

    def test_the_acting_user_rides_when_a_service_publishes_for_a_person(self):
        """``performed_by`` is overwritten downstream with the TRANSPORT principal.

        ``publish_event`` replaces whatever this factory put in ``performed_by`` with
        ``service:{id}`` for a service call, so an import-driven publish loses the
        human entirely — and the superseded-author notification then cannot tell a
        re-adopt from a stranger's publish, and pages the admin who started it about
        their own view. ``acting_user`` is the field that survives that overwrite.
        """
        detail = asdict(
            make_view_lifecycle_event(
                "published",
                tenant_id="tenant-a",
                entity_type_id="person",
                scope="tenant",
                version=3,
                performed_by="service:templates-service",
                superseded_version=2,
                superseded_author="a.reyes",
                acting_user="a.reyes",
            )
        )
        assert detail["acting_user"] == "a.reyes"

    def test_an_acting_user_that_only_restates_performed_by_is_dropped(self):
        """A key that can only repeat another one is noise on the bus."""
        detail = asdict(
            make_view_lifecycle_event(
                "published",
                tenant_id="tenant-a",
                entity_type_id="person",
                scope="tenant",
                version=2,
                performed_by="a.reyes",
                acting_user="a.reyes",
            )
        )
        assert "acting_user" not in detail

    def test_unknown_kind_is_a_hard_error(self):
        with pytest.raises(KeyError):
            make_view_lifecycle_event(
                "deleted",
                tenant_id="t",
                entity_type_id="person",
                scope="tenant",
                version=1,
                performed_by="u",
            )
