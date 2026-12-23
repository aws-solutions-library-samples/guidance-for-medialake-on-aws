"""Unit tests for the generalized project_schema_types worker.

The single worker consumes Schema Service events (``media-lake.schema``) and
keeps BOTH tenant type projections in sync, routed by ``detail.scope``:
``scope=entity`` → entity-type catalog (ENTITYTYPE#), ``scope=relationship`` →
relationship-type catalog (RELTYPE#). Tests cover routing for each scope, the
contract projection for relationship types, the missing-name skip, dual-prefix
removal on deprecate/archive, and the malformed-event → batch-failure path.

"""

import json
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_repository():
    """Patch the worker's module-level EntityRepository instance.

    ``get_entity_type`` answers "no row yet" unless a test says otherwise, so the handler
    starts every type with no recorded majors.
    """
    with patch("workers.project_schema_types.handler._repository") as mock:
        mock.get_entity_type.return_value = None
        mock.get_relationship_type.return_value = None
        mock.upsert_entity_type.return_value = True
        yield mock


_TENANT_ID = "tenant-abc"


def _make_sqs_event(envelopes: list[dict]) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(env),
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
            for i, env in enumerate(envelopes)
        ]
    }


def _envelope(detail_type: str, detail: dict) -> dict:
    return {
        "id": "evt-1",
        "source": "media-lake.schema",
        "detail-type": detail_type,
        "detail": detail,
        "time": "2024-01-01T00:00:00Z",
    }


class TestEntityScopePublished:
    """BlockVersionPublished (scope=entity) upserts an entity-type catalog row."""

    def test_entity_scope_published_upserts_type(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-character",
            "scope": "entity",
            "namespace": "entity.character",
            "display_name": "Character",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.upsert_entity_type.assert_called_once()
        args, kwargs = mock_repository.upsert_entity_type.call_args
        assert args[0] == _TENANT_ID
        assert args[1] == "sch-character"
        assert kwargs["slug"] == "character"
        assert kwargs["display_name"] == "Character"
        assert kwargs["origin"] == "tenant"
        mock_repository.upsert_relationship_type.assert_not_called()

    def test_system_tenant_publishes_system_origin(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-person",
            "scope": "entity",
            "namespace": "entity.person",
            "display_name": "Person",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        args, kwargs = mock_repository.upsert_entity_type.call_args
        assert args[0] == "SYSTEM"
        assert kwargs["slug"] == "person"
        assert kwargs["origin"] == "system"

    def test_presentation_bindings_are_persisted(self, mock_repository, lambda_context):
        """title/subtitle/thumbnail field-role pointers ride into the catalog row."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-character",
            "scope": "entity",
            "namespace": "entity.character",
            "display_name": "Character",
            "presentation": {
                "plural_display_name": "Characters",
                "icon": "user",
                "title_field": "name",
                "subtitle_field": "role",
                "thumbnail_field": "headshot",
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["title_field"] == "name"
        assert kwargs["subtitle_field"] == "role"
        assert kwargs["thumbnail_field"] == "headshot"

    def test_absent_presentation_bindings_pass_none(self, mock_repository, lambda_context):
        """No presentation block → binding kwargs are None (written-when-present)."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-x",
            "scope": "entity",
            "namespace": "entity.vehicle",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["title_field"] is None
        assert kwargs["subtitle_field"] is None
        assert kwargs["thumbnail_field"] is None
        assert kwargs["color"] is None

    def test_full_presentation_block_projects_color_too(self, mock_repository, lambda_context):
        """``color`` completes the four fields the entity page needs.

        The other three already rode the event (1.4); this is the field that made
        the block *reachable* from the entity plane rather than only from the read
        plane.
        """
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-character",
            "scope": "entity",
            "namespace": "entity.character",
            "display_name": "Character",
            "presentation": {
                "plural_display_name": "Characters",
                "icon": "user",
                "color": "blue",
                "title_field": "name",
                "subtitle_field": "role",
                "thumbnail_field": "headshot",
                # `list_columns` IS now projected — the Entities-surface card
                # is the consumer it was waiting for. `facet_order` still is not,
                # for a reason that has not changed: it is the SEARCH plane's fact and
                # `search_config` already consumes it there.
                "list_columns": ["name", "role"],
                "facet_order": ["role"],
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["color"] == "blue"
        assert kwargs["list_columns"] == ["name", "role"]
        assert "facet_order" not in kwargs

    def test_partial_presentation_block_leaves_the_rest_none(self, mock_repository, lambda_context):
        """A block declaring only some roles projects only those (all roles are optional)."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-vehicle",
            "scope": "entity",
            "namespace": "entity.vehicle",
            "presentation": {"title_field": "registration", "color": "amber"},
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["title_field"] == "registration"
        assert kwargs["color"] == "amber"
        assert kwargs["subtitle_field"] is None
        assert kwargs["thumbnail_field"] is None

    def test_republish_reprojects_the_changed_block(self, mock_repository, lambda_context):
        """A republish must update the projected block — and does, for free.

        ``_project_entity_type`` runs on EVERY ``BlockVersionPublished`` and
        ``upsert_entity_type`` is a full ``put_item``, so the second publish both
        overwrites the changed pointer AND drops the one the new block omits.
        Two events in one batch, so the ordering is the delivery ordering rather
        than two independent assertions.
        """
        from workers.project_schema_types.handler import handler

        first = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-character",
            "scope": "entity",
            "namespace": "entity.character",
            "presentation": {"subtitle_field": "role", "color": "blue"},
        }
        second = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-character",
            "scope": "entity",
            "namespace": "entity.character",
            "presentation": {"color": "rose"},
        }
        result = handler(
            _make_sqs_event(
                [
                    _envelope("BlockVersionPublished", first),
                    _envelope("BlockVersionPublished", second),
                ]
            ),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        calls = mock_repository.upsert_entity_type.call_args_list
        assert len(calls) == 2
        assert calls[0].kwargs["color"] == "blue"
        assert calls[0].kwargs["subtitle_field"] == "role"
        assert calls[1].kwargs["color"] == "rose"
        # The omitted pointer is passed as None, and the row is REPLACED, so the
        # stale `role` cannot survive the republish.
        assert calls[1].kwargs["subtitle_field"] is None

    def test_display_name_defaults_to_slug_when_absent(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-x",
            "scope": "entity",
            "namespace": "entity.vehicle",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["slug"] == "vehicle"
        assert kwargs["display_name"] == "vehicle"

    def test_entity_scope_without_name_is_skipped(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-noname", "scope": "entity"}
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.upsert_entity_type.assert_not_called()


class TestRelationshipScopePublished:
    """BlockVersionPublished (scope=relationship) upserts a relationship-type row."""

    def test_relationship_scope_published_projects_contract(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-memberof",
            "scope": "relationship",
            "namespace": "relationship.memberOf",
            "display_name": "Member Of",
            "relationship": {
                "source_types": ["person"],
                "target_types": ["organization"],
                "cardinality": "many_to_one",
                "reverse_label": "hasMember",
                "allow_circular": False,
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.upsert_relationship_type.assert_called_once()
        args, kwargs = mock_repository.upsert_relationship_type.call_args
        assert args[0] == _TENANT_ID
        assert args[1] == "sch-memberof"
        assert kwargs["name"] == "memberOf"
        assert kwargs["display_name"] == "Member Of"
        assert kwargs["reverse_label"] == "hasMember"
        assert kwargs["source_types"] == ["person"]
        assert kwargs["target_types"] == ["organization"]
        assert kwargs["cardinality"] == "many_to_one"
        assert kwargs["allow_circular"] is False
        # Hierarchy classification defaults False when the block omits it.
        assert kwargs["hierarchy"] is False
        assert kwargs["origin"] == "tenant"
        # A contract with no constraints projects an empty block, never a missing
        # key — the enforcement path reads this row and nothing else.
        assert kwargs["endpoint_constraints"] == {}
        # Routed to the relationship projection only — not the entity catalog.
        mock_repository.upsert_entity_type.assert_not_called()

    def test_endpoint_constraints_are_projected_verbatim(self, mock_repository, lambda_context):
        """The RELTYPE# row is the ONLY copy link-time enforcement reads.

        Dropping the block would widen ``portrays`` from
        ``human_person → character`` to ``person → person``, which permits
        everything — a silent loss of the constraint the type exists for.
        """
        from workers.project_schema_types.handler import handler

        constraints = {
            "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
            "target": {
                "entity_type_id": "person",
                "fields": {"identityKind": ["fictional_character", "animated_character"]},
            },
        }
        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-relationship-portrays",
            "scope": "relationship",
            "namespace": "relationship.portrays",
            "display_name": "Portrays",
            "relationship": {
                "source_types": ["person"],
                "target_types": ["person"],
                "cardinality": "many_to_many",
                "reverse_label": "portrayedBy",
                "allow_circular": False,
                "endpoint_constraints": constraints,
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["endpoint_constraints"] == constraints
        assert kwargs["origin"] == "system"

    def test_hierarchy_classification_is_projected(self, mock_repository, lambda_context):
        """Hierarchy=True rides the contract block into the RELTYPE#
        row, so the context-summary ancestry walker can key on it."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-rel-partof",
            "scope": "relationship",
            "namespace": "relationship.partOf",
            "display_name": "Part Of",
            "relationship": {
                "source_types": ["location"],
                "target_types": ["location"],
                "cardinality": "many_to_one",
                "reverse_label": "hasPart",
                "allow_circular": False,
                "hierarchy": True,
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["hierarchy"] is True
        assert kwargs["origin"] == "system"

    def test_endpoint_pairs_and_ontology_refs_are_projected(self, mock_repository, lambda_context):
        """The pairs are the ENFORCEMENT copy link time reads,
        so they ride verbatim; the interop CURIEs ride the presentation block."""
        from workers.project_schema_types.handler import handler

        pairs = [
            {
                "source": "location",
                "target": "narrative-location",
                "edge_values": {"depictionType": "depiction"},
            }
        ]
        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-relationship-depicts",
            "scope": "relationship",
            "namespace": "relationship.depicts",
            "major": 1,
            "display_name": "Depicts",
            "presentation": {"ontology_refs": ["omc:Depiction", "not a curie"]},
            "relationship": {
                "source_types": ["location"],
                "target_types": ["narrative-location"],
                "cardinality": "many_to_many",
                "reverse_label": "depictedBy",
                "endpoint_pairs": pairs,
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["endpoint_pairs"] == pairs
        # Annotation, not a rule: a malformed entry is dropped, never fatal.
        assert kwargs["ontology_refs"] == ["omc:Depiction"]

    def test_a_contracts_edge_field_summary_is_projected(self, mock_repository, lambda_context):
        """The summary is what the link path checks edge values against and what
        the relationship-type wire offers the link dialog."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-relationship-depicts",
            "scope": "relationship",
            "namespace": "relationship.depicts",
            "major": 1,
            "display_name": "Depicts",
            "relationship": {"source_types": ["location"], "target_types": ["narrative-location"]},
            "fields": [
                {
                    "name": "depictionScope",
                    "display_name": "Depiction Scope",
                    "type": "enum",
                    "allowed_values": ["exterior", "interior"],
                    "required": False,
                    "editable": True,
                    "system_defined": False,
                },
                {"name": "note", "type": "string", "allowed_values": None},
                {"name": "", "type": "string"},
            ],
        }
        handler(_make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context)

        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["fields"] == [
            {
                "name": "depictionScope",
                "type": "enum",
                "display_name": "Depiction Scope",
                "required": False,
                "editable": True,
                "system_defined": False,
                "allowed_values": ["exterior", "interior"],
            },
            {
                "name": "note",
                "type": "string",
                "display_name": "note",
                "required": False,
                "editable": True,
                "system_defined": False,
            },
        ]

    def test_an_event_without_a_summary_projects_none_not_empty(
        self, mock_repository, lambda_context
    ):
        """None reads back as UNKNOWN (rules skip); [] would claim "no fields" and fail
        every binding."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-memberof",
            "scope": "relationship",
            "namespace": "relationship.memberOf",
            "major": 1,
            "relationship": {},
        }
        handler(_make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context)

        assert mock_repository.upsert_relationship_type.call_args.kwargs["fields"] is None

    def test_an_entity_types_field_summary_is_projected(self, mock_repository, lambda_context):
        """The view validator reads a seeded type's field set off this row, because the
        SYSTEM partition's blocks cannot be resolved by any consumer."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-entity-location",
            "scope": "entity",
            "namespace": "entity.location",
            "major": 1,
            "fields": [{"name": "coordinates", "type": "geoPoint"}],
        }
        handler(_make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context)

        fields = mock_repository.upsert_entity_type.call_args.kwargs["fields"]
        assert [(f["name"], f["type"]) for f in fields] == [("coordinates", "geoPoint")]

    def test_a_presentation_edit_keeps_the_summary_the_last_publish_stored(
        self, mock_repository, lambda_context
    ):
        """The presentation event carries no summary and the row write is a full replace, so
        without carrying the stored summary forward a re-label would erase the field set."""
        from workers.project_schema_types.handler import handler

        stored = [{"name": "coordinates", "type": "geoPoint", "display_name": "Coordinates"}]
        mock_repository.get_entity_type.return_value = {"fields": stored}
        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "blk-location",
            "namespace": "entity.location",
            "scope": "entity",
            "status": "active",
            "presentation": {"plural_display_name": "Places"},
            "updated_at": "2026-10-14T00:00:00+00:00",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.get_entity_type.assert_any_call(_TENANT_ID, "blk-location")
        fields = mock_repository.upsert_entity_type.call_args.kwargs["fields"]
        assert [(f["name"], f["type"]) for f in fields] == [("coordinates", "geoPoint")]

    def test_an_entity_types_geo_role_and_ontology_refs_are_projected(
        self, mock_repository, lambda_context
    ):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-system-entity-location",
            "scope": "entity",
            "namespace": "entity.location",
            "major": 1,
            "display_name": "Location",
            "presentation": {
                "plural_display_name": "Locations",
                "geo_field": "coordinates",
                "ontology_refs": ["omc:Location", "ec:Location"],
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["geo_field"] == "coordinates"
        assert kwargs["ontology_refs"] == ["omc:Location", "ec:Location"]

    def test_relationship_system_tenant_is_system_origin(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "sch-relatedto",
            "scope": "relationship",
            "namespace": "relationship.relatedTo",
            "display_name": "Related To",
            "relationship": {
                "source_types": ["person"],
                "target_types": ["person"],
                "cardinality": "many_to_many",
                "reverse_label": "relatedTo",
                "allow_circular": True,
            },
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["origin"] == "system"
        assert kwargs["allow_circular"] is True

    def test_relationship_without_contract_defaults_unconstrained(
        self, mock_repository, lambda_context
    ):
        """A relationship publish missing the contract block still projects (degraded)."""
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-x",
            "scope": "relationship",
            "namespace": "relationship.linksTo",
            "display_name": "Links To",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["source_types"] == []
        assert kwargs["target_types"] == []
        assert kwargs["cardinality"] == "many_to_many"

    def test_relationship_without_name_is_skipped(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-noname", "scope": "relationship"}
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.upsert_relationship_type.assert_not_called()


class TestNonTypeScope:
    """Asset/collection publishes are not type-catalog entries → no-op."""

    def test_asset_scope_is_ignored(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-asset",
            "scope": "asset",
            "namespace": "video.base",
            "display_name": "Video",
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.upsert_entity_type.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()


class TestBlockRemoval:
    """Deprecate/Archive remove from BOTH projections, keyed by schema_id."""

    def test_block_deprecated_removes_from_both_prefixes(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-character"}
        result = handler(_make_sqs_event([_envelope("BlockDeprecated", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.remove_entity_type.assert_called_once_with(
            _TENANT_ID, "sch-character", removed_at="2024-01-01T00:00:00Z"
        )
        mock_repository.remove_relationship_type.assert_called_once_with(
            _TENANT_ID, "sch-character"
        )
        mock_repository.upsert_entity_type.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()

    def test_block_archived_removes_from_both_prefixes(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-memberof"}
        result = handler(_make_sqs_event([_envelope("BlockArchived", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.remove_entity_type.assert_called_once_with(
            _TENANT_ID, "sch-memberof", removed_at="2024-01-01T00:00:00Z"
        )
        mock_repository.remove_relationship_type.assert_called_once_with(_TENANT_ID, "sch-memberof")


class TestRoutingAndErrors:
    """Unhandled detail-types are ignored; malformed events fail the record."""

    def test_unhandled_detail_type_is_ignored(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-1",
            "scope": "entity",
            "namespace": "entity.x",
        }
        result = handler(_make_sqs_event([_envelope("SchemaCreated", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.upsert_entity_type.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()
        mock_repository.remove_entity_type.assert_not_called()

    def test_missing_block_id_reports_only_that_record(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        good = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-ok",
            "scope": "entity",
            "namespace": "entity.ok",
        }
        bad = {"tenant_id": _TENANT_ID, "scope": "entity", "namespace": "entity.x"}  # no block_id
        event = _make_sqs_event(
            [
                _envelope("BlockVersionPublished", good),
                _envelope("BlockVersionPublished", bad),
            ]
        )

        result = handler(event, lambda_context)

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-1"]
        mock_repository.upsert_entity_type.assert_called_once()

    def test_missing_tenant_id_reports_only_that_record(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        good = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-ok",
            "scope": "entity",
            "namespace": "entity.ok",
        }
        bad = {"block_id": "sch-1", "scope": "entity", "namespace": "entity.x"}  # no tenant_id
        event = _make_sqs_event(
            [
                _envelope("BlockVersionPublished", good),
                _envelope("BlockVersionPublished", bad),
            ]
        )

        result = handler(event, lambda_context)

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-1"]


class TestTheBlockPublishProjects:
    """`BlockVersionPublished` — the vocabulary this worker once ignored entirely.

    Every test here would have passed vacuously then, because the worker's dispatch
    compared against a different hardcoded string: a block envelope fell through every
    branch and the handler returned success having written nothing. That is why these
    assert the WRITE, not the absence of an exception.
    """

    def _v2_relationship(self, **over):
        detail = {
            "block_id": "blk-mentions",
            "tenant_id": _TENANT_ID,
            "namespace": "relationship.mentions",
            "scope": "relationship",
            "major": 1,
            "display_name": "Mentions",
            "relationship": {
                "source_types": ["asset", "story"],
                "target_types": ["person", "organization"],
                "cardinality": "many_to_many",
                "reverse_label": "mentioned in",
                "allow_circular": False,
                "hierarchy": False,
                "endpoint_constraints": {},
            },
        }
        detail.update(over)
        return detail

    def test_a_v2_relationship_publish_writes_the_catalog_row(
        self, mock_repository, lambda_context
    ):
        """The exact failure reported from a fresh install: an imported `mentions` type was
        absent from this catalog, so the link route answered 404 and the pipeline node died."""
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", self._v2_relationship())]),
            lambda_context,
        )

        mock_repository.upsert_relationship_type.assert_called_once()
        args, kwargs = mock_repository.upsert_relationship_type.call_args
        # The id the link route matches, derived from the namespace: BARE.
        assert kwargs["name"] == "mentions"
        # The row key is the block id (SK = RELTYPE#{id}).
        assert args[1] == "blk-mentions"
        # And the contract link-time enforcement reads.
        assert kwargs["source_types"] == ["asset", "story"]
        assert kwargs["target_types"] == ["person", "organization"]
        assert kwargs["reverse_label"] == "mentioned in"
        assert kwargs["status"] == "active"
        assert kwargs["origin"] == "tenant"

    def test_a_v2_entity_publish_writes_the_entity_type_row(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [
                    _envelope(
                        "BlockVersionPublished",
                        {
                            "block_id": "blk-organization",
                            "tenant_id": _TENANT_ID,
                            "namespace": "entity.organization",
                            "scope": "entity",
                            "major": 1,
                            "display_name": "Organization",
                            "presentation": {
                                "plural_display_name": "Organizations",
                                "icon": "building",
                            },
                        },
                    )
                ]
            ),
            lambda_context,
        )

        mock_repository.upsert_entity_type.assert_called_once()
        args, kwargs = mock_repository.upsert_entity_type.call_args
        assert args[1] == "blk-organization"
        # `slug`, not `name`: the repository's parameter is the SLUG an entity row's
        # `entity_type_id` actually holds, and the projector derives it from the V2
        # namespace (`entity.organization` -> `organization`). Asserting `name` here
        # raised KeyError while the projection itself was correct — the assertion was
        # stale, not the behaviour. Note the two repository signatures differ: `slug` on
        # the entity-type row, `name` on the relationship-type row, with the id derived
        # from the namespace either way.
        assert kwargs["slug"] == "organization"
        # The presentation half learned the hard way — without it every list header and
        # type badge renders a default while the schema declares otherwise.
        assert kwargs["plural_display_name"] == "Organizations"
        assert kwargs["icon"] == "building"
        mock_repository.upsert_relationship_type.assert_not_called()

    def test_an_asset_scope_block_is_not_a_type_catalog_entry(
        self, mock_repository, lambda_context
    ):
        """Most V2 publishes are asset blocks; they must not become types."""
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [
                    _envelope(
                        "BlockVersionPublished",
                        {
                            "block_id": "blk-descriptive",
                            "tenant_id": _TENANT_ID,
                            "namespace": "descriptive.base",
                            "scope": "asset",
                            "major": 1,
                        },
                    )
                ]
            ),
            lambda_context,
        )
        mock_repository.upsert_entity_type.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()

    @pytest.mark.parametrize("detail_type", ["BlockDeprecated", "BlockArchived"])
    def test_the_v2_retire_events_remove_from_both_projections(
        self, mock_repository, lambda_context, detail_type
    ):
        """Keyed by block id, and attempted against both prefixes because these events
        carry no scope."""
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [_envelope(detail_type, {"block_id": "blk-mentions", "tenant_id": _TENANT_ID})]
            ),
            lambda_context,
        )
        mock_repository.remove_entity_type.assert_called_once_with(
            _TENANT_ID, "blk-mentions", removed_at="2024-01-01T00:00:00Z"
        )
        mock_repository.remove_relationship_type.assert_called_once_with(_TENANT_ID, "blk-mentions")

    @pytest.mark.parametrize("detail_type", ["BlockVersionDeprecated", "BlockVersionArchived"])
    def test_retiring_one_major_does_not_remove_the_type(
        self, mock_repository, lambda_context, detail_type
    ):
        """A major retiring is not the type retiring. Treating these as removals would
        delete a live type's row the moment an old major was tidied up."""
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [
                    _envelope(
                        detail_type,
                        {"block_id": "blk-mentions", "tenant_id": _TENANT_ID, "major": 1},
                    )
                ]
            ),
            lambda_context,
        )
        mock_repository.remove_entity_type.assert_not_called()
        mock_repository.remove_relationship_type.assert_not_called()


class TestTheResolvableMajor:
    """``ENTITYTYPE#.resolvable_major`` is the major ``GET /entities?type=`` reads field
    capabilities from. A publish records its major as active; a version deprecate keeps it
    only as a fallback; a version archive drops it. Same rule as the Schema Service's own
    resolvable major (highest active, else highest deprecated)."""

    def _publish(self, major, **over):
        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "blk-person",
            "namespace": "entity.person",
            "scope": "entity",
            "major": major,
            "display_name": "Person",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        detail.update(over)
        return _envelope("BlockVersionPublished", detail)

    def _retire(self, detail_type, major):
        return _envelope(
            detail_type, {"tenant_id": _TENANT_ID, "block_id": "blk-person", "major": major}
        )

    def _row(self, statuses, revision=3):
        return {"entity_type_id": "person", "major_statuses": statuses, "majors_revision": revision}

    def test_a_publish_records_its_major_as_active(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        handler(_make_sqs_event([self._publish(1)]), lambda_context)
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["major_statuses"] == {"1": "active"}
        assert kwargs["majors_revision"] is None

    def test_a_new_major_joins_the_recorded_ones(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = self._row({"1": "active"})
        handler(_make_sqs_event([self._publish(2)]), lambda_context)
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["major_statuses"] == {"1": "active", "2": "active"}
        assert kwargs["majors_revision"] == 3

    def test_a_presentation_edit_carries_the_majors_through(self, mock_repository, lambda_context):
        """The row is a full put; without the carry a label edit would erase the majors."""
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = self._row({"2": "active"})
        envelope = _envelope(
            "BlockPresentationUpdated",
            {
                "tenant_id": _TENANT_ID,
                "block_id": "blk-person",
                "namespace": "entity.person",
                "scope": "entity",
                "status": "active",
                "presentation": {"plural_display_name": "People"},
                "updated_at": "2026-02-01T00:00:00Z",
            },
        )
        handler(_make_sqs_event([envelope]), lambda_context)
        assert mock_repository.upsert_entity_type.call_args.kwargs["major_statuses"] == {
            "2": "active"
        }

    def test_a_stale_publish_still_records_its_major(self, mock_repository, lambda_context):
        """A presentation edit that overtook the publish on the queue holds newer labels but
        may predate the major; the major is recorded without touching the labels."""
        from workers.project_schema_types.handler import handler

        mock_repository.upsert_entity_type.return_value = False
        mock_repository.get_entity_type.return_value = self._row({"1": "active"})
        handler(_make_sqs_event([self._publish(2)]), lambda_context)
        mock_repository.set_entity_type_majors.assert_called_once_with(
            _TENANT_ID, "blk-person", {"1": "active", "2": "active"}, expected_revision=3
        )

    def test_deprecating_a_major_demotes_it(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = self._row({"1": "active", "2": "active"})
        handler(_make_sqs_event([self._retire("BlockVersionDeprecated", 2)]), lambda_context)
        mock_repository.set_entity_type_majors.assert_called_once_with(
            _TENANT_ID, "blk-person", {"1": "active", "2": "deprecated"}, expected_revision=3
        )

    def test_archiving_a_major_drops_it(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = self._row({"1": "deprecated", "2": "active"})
        handler(_make_sqs_event([self._retire("BlockVersionArchived", 1)]), lambda_context)
        mock_repository.set_entity_type_majors.assert_called_once_with(
            _TENANT_ID, "blk-person", {"2": "active"}, expected_revision=3
        )

    def test_retiring_an_unrecorded_major_writes_nothing(self, mock_repository, lambda_context):
        """A relationship block, or a major this row never saw: nothing to demote."""
        from workers.project_schema_types.handler import handler

        result = handler(
            _make_sqs_event([self._retire("BlockVersionDeprecated", 4)]), lambda_context
        )
        assert result["batchItemFailures"] == []
        mock_repository.set_entity_type_majors.assert_not_called()

    def test_a_relationship_block_demotes_its_own_row(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        mock_repository.get_relationship_type.return_value = {
            "relationship_type_id": "memberOf",
            "major_statuses": {"1": "active", "2": "active"},
            "majors_revision": 2,
        }
        envelope = _envelope(
            "BlockVersionArchived",
            {"tenant_id": _TENANT_ID, "block_id": "blk-memberof", "major": 2},
        )
        handler(_make_sqs_event([envelope]), lambda_context)
        mock_repository.set_relationship_type_majors.assert_called_once_with(
            _TENANT_ID, "blk-memberof", {"1": "active"}, expected_revision=2
        )
        mock_repository.set_entity_type_majors.assert_not_called()

    def test_a_second_relationship_major_is_recorded_beside_the_first(
        self, mock_repository, lambda_context
    ):
        from workers.project_schema_types.handler import handler

        mock_repository.get_relationship_type.return_value = {
            "relationship_type_id": "memberOf",
            "major_statuses": {"1": "active"},
            "majors_revision": 1,
        }
        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "blk-memberof",
            "scope": "relationship",
            "namespace": "relationship.memberOf",
            "major": 2,
            "relationship": {"source_types": ["person"], "target_types": ["organization"]},
        }
        handler(_make_sqs_event([_envelope("BlockVersionPublished", detail)]), lambda_context)
        kwargs = mock_repository.upsert_relationship_type.call_args.kwargs
        assert kwargs["major_statuses"] == {"1": "active", "2": "active"}
        assert kwargs["majors_revision"] == 1

    def test_a_retire_without_a_major_is_a_batch_failure(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        envelope = _envelope(
            "BlockVersionDeprecated", {"tenant_id": _TENANT_ID, "block_id": "blk-person"}
        )
        result = handler(_make_sqs_event([self._publish(1), envelope]), lambda_context)
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-1"}]

    def test_the_resolvable_major_rule(self):
        from infra.repositories import resolvable_major_of

        assert resolvable_major_of({"1": "active", "3": "active", "4": "deprecated"}) == 3
        assert resolvable_major_of({"1": "deprecated", "2": "deprecated"}) == 2
        assert resolvable_major_of({}) is None
        assert resolvable_major_of(None) is None


class TestBlockPresentationUpdated:
    """The presentation-PATCH signal re-labels the catalog row — nothing else.

    No pointer projection, no relationship contract, no removal: a mutable
    presentation edit is labels and field-role bindings only. The two guards
    (non-active skip, monotonic ordering) each close a real race — see the
    worker's routing comment.
    """

    def _detail(self, **overrides):
        detail = {
            "block_id": "blk-episode",
            "tenant_id": _TENANT_ID,
            "namespace": "entity.episode",
            "scope": "entity",
            "display_name": "Episode",
            "status": "active",
            "presentation": {
                "icon": "film",
                "plural_display_name": "Episodes",
                "title_field": "name",
                "subtitle_field": "episodeNumber",
                "list_columns": ["name", "episodeNumber"],
            },
            "previous_presentation": {"icon": "film"},
            "updated_at": "2026-09-08T01:00:00+00:00",
        }
        detail.update(overrides)
        return detail

    def test_an_entity_presentation_update_relabels_the_row(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", self._detail())]),
            lambda_context,
        )

        mock_repository.upsert_entity_type.assert_called_once()
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["slug"] == "episode"
        assert kwargs["plural_display_name"] == "Episodes"
        assert kwargs["title_field"] == "name"
        assert kwargs["subtitle_field"] == "episodeNumber"
        assert kwargs["list_columns"] == ["name", "episodeNumber"]
        # The ordering fact reaches the conditional put.
        assert kwargs["source_updated_at"] == "2026-09-08T01:00:00+00:00"
        # A label edit moves no pointers and projects no relationship contract.
        mock_repository.upsert_schema_pointer.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()

    def test_a_non_active_block_does_not_resurrect_its_row(self, mock_repository, lambda_context):
        """A late PATCH event for a deprecated block must not recreate the row
        the retire event deleted — `status` rides the event exactly for this."""
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [_envelope("BlockPresentationUpdated", self._detail(status="deprecated"))]
            ),
            lambda_context,
        )
        mock_repository.upsert_entity_type.assert_not_called()

    def test_a_non_entity_scope_is_ignored(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event(
                [
                    _envelope(
                        "BlockPresentationUpdated",
                        self._detail(scope="relationship", namespace="relationship.mentions"),
                    )
                ]
            ),
            lambda_context,
        )
        mock_repository.upsert_entity_type.assert_not_called()
        mock_repository.upsert_relationship_type.assert_not_called()

    def test_a_publish_event_carries_its_ordering_fact_too(self, mock_repository, lambda_context):
        """BlockVersionPublished stamps `updated_at` at emit; the projection
        passes it through so BOTH families order against one clock."""
        from workers.project_schema_types.handler import handler

        detail = {
            "block_id": "blk-episode",
            "tenant_id": _TENANT_ID,
            "namespace": "entity.episode",
            "scope": "entity",
            "display_name": "Episode",
            "presentation": {"plural_display_name": "Episodes"},
            "updated_at": "2026-09-08T02:00:00+00:00",
            "resolved_version": "1",
            "content_hash": "h",
            "major": 1,
        }
        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail)]),
            lambda_context,
        )
        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["source_updated_at"] == "2026-09-08T02:00:00+00:00"


class TestLooseBlobSwitchOnTheTypeRow:
    """The type row keeps the live version's closure and the block's loose-blob switch."""

    def _publish(self, **extra) -> dict:
        return {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-person",
            "scope": "entity",
            "namespace": "entity.person",
            "display_name": "Person",
            "major": 1,
            "publish_seq": 3,
            "open": True,
            "loose_blob_index": True,
            **extra,
        }

    def test_a_publish_stores_the_closure_and_the_switch(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", self._publish())]), lambda_context
        )

        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["open_version"] is True and kwargs["loose_blob_index"] is True
        assert kwargs["settings_seq"] == 3

    def test_a_publish_older_than_a_settings_change_keeps_the_newer_switch(
        self, mock_repository, lambda_context
    ):
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = {
            "loose_blob_index": False,
            "settings_seq": 9,
            "open": True,
        }
        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", self._publish())]), lambda_context
        )

        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["loose_blob_index"] is False and kwargs["settings_seq"] == 9

    def test_a_presentation_edit_keeps_the_stored_switch(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        mock_repository.get_entity_type.return_value = {
            "loose_blob_index": True,
            "settings_seq": 3,
            "open": True,
        }
        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-person",
            "scope": "entity",
            "namespace": "entity.person",
            "display_name": "Person",
            "status": "active",
            "presentation": {},
            "previous_presentation": {},
            "updated_at": "2026-12-17T00:00:00Z",
        }
        handler(_make_sqs_event([_envelope("BlockPresentationUpdated", detail)]), lambda_context)

        kwargs = mock_repository.upsert_entity_type.call_args.kwargs
        assert kwargs["open_version"] is True and kwargs["loose_blob_index"] is True

    def test_a_settings_change_moves_the_switch_in_place(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-person",
            "scope": "entity",
            "namespace": "entity.person",
            "publish_seq": 7,
            "changed": ["loose_blob_index"],
            "loose_blob_index": False,
        }
        result = handler(
            _make_sqs_event([_envelope("BlockSettingsUpdated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.set_entity_type_loose_blob_index.assert_called_once_with(
            _TENANT_ID, "sch-person", enabled=False, seq=7
        )

    def test_a_settings_change_of_another_scope_is_ignored(self, mock_repository, lambda_context):
        from workers.project_schema_types.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "blk-1",
            "scope": "asset",
            "publish_seq": 7,
            "loose_blob_index": True,
        }
        handler(_make_sqs_event([_envelope("BlockSettingsUpdated", detail)]), lambda_context)

        mock_repository.set_entity_type_loose_blob_index.assert_not_called()
