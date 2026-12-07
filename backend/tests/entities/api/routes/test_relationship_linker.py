"""Unit tests for the relationship link orchestration (relationship_linker).

Covers resolve → enforce → persist → emit: relationship-type resolution (404 on
unknown), target loading (404 on missing/deleted), endpoint/circular/cardinality
enforcement (SCHEMA-023/024), in-batch cardinality accumulation, and the persist
+ RelationshipCreated emission.

"""

from unittest.mock import patch

import pytest
from domain.relationships import CardinalityViolationError, InvalidEndpointError

from models import CreateRelationshipRequest
from shared_utilities.exceptions import NotFoundError
from tests._support.activity import committing

_TENANT = "tenant-abc"
_USER = "user-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _reltype_row(
    *,
    name="memberOf",
    source_types=None,
    target_types=None,
    cardinality="many_to_many",
    allow_circular=False,
    origin="tenant",
) -> dict:
    return {
        "relationship_type_id": name,
        "display_name": name,
        "reverse_label": "hasMember",
        "source_types": source_types if source_types is not None else ["person"],
        "target_types": target_types if target_types is not None else ["organization"],
        "cardinality": cardinality,
        "allow_circular": allow_circular,
        "origin": origin,
        "status": "active",
        "source_schema_id": f"sch-{name}",
    }


def _entity(entity_id: str, entity_type_id: str, *, status: str = "active") -> dict:
    return {"entity_id": entity_id, "entity_type_id": entity_type_id, "status": status}


def _configure(mock_repo, *, reltype_row, target, source_count=0, target_count=0):
    """Wire the common repo mock surface used by validate_link."""
    mock_repo.list_relationship_types.side_effect = lambda t: [reltype_row] if t == _TENANT else []
    mock_repo.get.side_effect = lambda t, eid: target if eid == target.get("entity_id") else None
    mock_repo.count_relationships_of_type.side_effect = lambda t, eid, rt, *, as_source: (
        source_count if as_source else target_count
    )


def _link(target_id="e-tgt", rel_type="memberOf", metadata=None) -> CreateRelationshipRequest:
    return CreateRelationshipRequest(
        relationship_type=rel_type, target_entity_id=target_id, metadata=metadata or {}
    )


class TestResolveRelationshipType:
    @patch("routes.relationship_linker._repository")
    def test_unknown_type_raises_404(self, mock_repo):
        from routes.relationship_linker import resolve_relationship_type

        mock_repo.list_relationship_types.return_value = []
        with pytest.raises(NotFoundError):
            resolve_relationship_type(_TENANT, "nope")


class TestValidateLink:
    @patch("routes.relationship_linker._repository")
    def test_happy_path_returns_type_and_target_type(self, mock_repo):
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo,
            reltype_row=_reltype_row(cardinality="many_to_one"),
            target=_entity("e-tgt", "organization"),
        )

        rel_type, target_type = validate_link(
            _TENANT, source_id="e-src", source_type="person", link=_link()
        )
        assert rel_type.id == "memberOf"
        assert target_type == "organization"

    @patch("routes.relationship_linker._repository")
    def test_target_missing_raises_404(self, mock_repo):
        from routes.relationship_linker import validate_link

        mock_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == _TENANT else []
        )
        mock_repo.get.return_value = None
        with pytest.raises(NotFoundError):
            validate_link(_TENANT, source_id="e-src", source_type="person", link=_link())

    @patch("routes.relationship_linker._repository")
    def test_soft_deleted_target_raises_404(self, mock_repo):
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo,
            reltype_row=_reltype_row(),
            target=_entity("e-tgt", "organization", status="deleted"),
        )
        with pytest.raises(NotFoundError):
            validate_link(_TENANT, source_id="e-src", source_type="person", link=_link())

    @patch("routes.relationship_linker._repository")
    def test_endpoint_violation_raises_schema_023(self, mock_repo):
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo, reltype_row=_reltype_row(), target=_entity("e-tgt", "person")
        )  # target is person, not organization
        with pytest.raises(InvalidEndpointError) as exc:
            validate_link(_TENANT, source_id="e-src", source_type="person", link=_link())
        assert exc.value.error_code == "SCHEMA-023"

    @patch("routes.relationship_linker._repository")
    def test_self_link_raises_schema_023(self, mock_repo):
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo,
            reltype_row=_reltype_row(source_types=["person"], target_types=["person"]),
            target=_entity("e-same", "person"),
        )
        with pytest.raises(InvalidEndpointError) as exc:
            validate_link(
                _TENANT, source_id="e-same", source_type="person", link=_link(target_id="e-same")
            )
        assert exc.value.error_code == "SCHEMA-023"

    @patch("routes.relationship_linker._repository")
    def test_cardinality_violation_raises_schema_024(self, mock_repo):
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo,
            reltype_row=_reltype_row(cardinality="many_to_one"),
            target=_entity("e-tgt", "organization"),
            source_count=1,  # source already has one memberOf → many_to_one violated
        )
        with pytest.raises(CardinalityViolationError) as exc:
            validate_link(_TENANT, source_id="e-src", source_type="person", link=_link())
        assert exc.value.error_code == "SCHEMA-024"

    @patch("routes.relationship_linker._repository")
    def test_in_batch_extra_source_triggers_cardinality(self, mock_repo):
        """extra_source accounts for earlier links in the same inline batch."""
        from routes.relationship_linker import validate_link

        _configure(
            mock_repo,
            reltype_row=_reltype_row(cardinality="many_to_one"),
            target=_entity("e-tgt", "organization"),
            source_count=0,  # DB says zero, but the batch already added one
        )
        with pytest.raises(CardinalityViolationError):
            validate_link(
                _TENANT, source_id="e-src", source_type="person", link=_link(), extra_source=1
            )


class TestPersistAndLink:
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_persist_link_creates_and_emits(self, mock_repo, mock_publish):
        from domain.relationship_types import RelationshipType
        from routes.relationship_linker import persist_link

        mock_repo.get_relationship.return_value = None

        mock_repo.create_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-x",
                "SK": "REL#e-src#rel-x",
            },
        )
        rel_type = RelationshipType(id="memberOf", display_name="Member Of")

        forward, created = persist_link(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={"confidence": 0.9}),
            rel_type=rel_type,
            target_type="organization",
        )

        assert forward["relationship_id"] == "rel-x"
        assert created is True
        mock_repo.create_relationship.assert_called_once()
        kwargs = mock_repo.create_relationship.call_args.kwargs
        assert kwargs["relationship_type"] == "memberOf"
        assert kwargs["source_id"] == "e-src"
        assert kwargs["target_id"] == "e-tgt"

        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "RelationshipCreated"
        assert event.relationship_type == "memberOf"
        assert event.source_id == "e-src"
        assert event.target_id == "e-tgt"
        assert event.confidence == 0.9

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_persist_link_carries_the_edge_time_anchor(self, mock_repo, mock_publish):
        """The authored range must ride the event, or the graph can never show it.

        ``graph_contract`` exposes ``startDate``/``endDate`` per edge, and the graph
        renderer paints a time-anchored edge differently and gives it a range column.
        Nothing populated them, so every real edge reported ``startDate: null``.
        Read with the same key ladder as the read contract, so either casing works.
        """
        from domain.relationship_types import RelationshipType
        from routes.relationship_linker import persist_link

        mock_repo.get_relationship.return_value = None

        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: {"relationship_id": "rel-x"}
        )

        persist_link(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={"startDate": "2024-03-04", "end_date": " 2024-07-19 "}),
            rel_type=RelationshipType(id="shotAt", display_name="Shot At"),
            target_type="location",
        )

        event = mock_publish.call_args[0][0]
        assert event.start_date == "2024-03-04"
        # Trimmed, because the contract exposes it verbatim to the renderer.
        assert event.end_date == "2024-07-19"

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_persist_link_reports_no_anchor_when_none_is_authored(self, mock_repo, mock_publish):
        """An unanchored edge must not claim a range.

        A blank or non-string value would make an edge report itself as
        time-anchored, which is exactly what paints the dashed stroke.
        """
        from domain.relationship_types import RelationshipType
        from routes.relationship_linker import persist_link

        mock_repo.get_relationship.return_value = None

        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: {"relationship_id": "rel-x"}
        )

        persist_link(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={"startDate": "", "endDate": {"date": "2024-01-01"}}),
            rel_type=RelationshipType(id="shotAt", display_name="Shot At"),
            target_type="location",
        )

        event = mock_publish.call_args[0][0]
        assert event.start_date is None
        assert event.end_date is None

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_link_entity_end_to_end(self, mock_repo, mock_publish):
        from routes.relationship_linker import link_entity

        _configure(
            mock_repo,
            reltype_row=_reltype_row(cardinality="many_to_one"),
            target=_entity("e-tgt", "organization"),
        )
        mock_repo.get_relationship.return_value = None
        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: {"relationship_id": "rel-x"}
        )

        forward, created = link_entity(
            _TENANT, _USER, source_id="e-src", source_type="person", link=_link()
        )
        assert created is True

        assert forward["relationship_id"] == "rel-x"
        mock_publish.assert_called_once()


class TestLinkIdempotency:
    """Writing one entity->entity link twice leaves one row and one event."""

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_replay_of_a_one_to_one_link_returns_it_instead_of_schema_024(
        self, mock_repo, mock_publish
    ):
        from routes.relationship_linker import link_entity

        _configure(
            mock_repo,
            reltype_row=_reltype_row(cardinality="one_to_one"),
            target=_entity("e-tgt", "organization"),
            source_count=1,
            target_count=1,
        )
        mock_repo.get_relationship.return_value = {"relationship_id": "rel-existing"}

        forward, created = link_entity(
            _TENANT, _USER, source_id="e-src", source_type="person", link=_link()
        )

        assert created is False
        assert forward["relationship_id"] == "rel-existing"
        mock_repo.create_relationship.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_persist_derives_the_id_and_converges_on_a_lost_race(self, mock_repo, mock_publish):
        from domain.relationship_identity import relationship_id_for
        from domain.relationship_types import RelationshipType
        from routes.relationship_linker import persist_link

        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: None
        )  # concurrent writer won
        mock_repo.get_relationship.return_value = {"relationship_id": "rel-won"}

        forward, created = persist_link(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={"confidence": 0.4}),
            rel_type=RelationshipType(id="memberOf", display_name="Member Of"),
            target_type="organization",
        )

        # Read from the target's copy and labelled as the source sees it.
        assert (forward, created) == (
            {"relationship_id": "rel-won", "direction": "outgoing"},
            False,
        )
        assert mock_repo.get_relationship.call_args.args[1] == "e-tgt"
        kwargs = mock_repo.create_relationship.call_args.kwargs
        assert kwargs["if_absent"] is True
        assert kwargs["relationship_id"] == relationship_id_for(
            tenant_id=_TENANT, relationship_type="memberOf", source_id="e-src", target_id="e-tgt"
        )
        mock_publish.assert_not_called()

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    def test_two_stints_are_two_links(self, mock_repo, mock_publish):
        from domain.relationship_types import RelationshipType
        from routes.relationship_linker import persist_link

        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *a, **k: {"relationship_id": k["relationship_id"]}
        )
        rel = RelationshipType(id="memberOf", display_name="Member Of")
        ids = {
            persist_link(
                _TENANT,
                _USER,
                source_id="e-src",
                source_type="person",
                link=_link(metadata={"startDate": start}),
                rel_type=rel,
                target_type="organization",
            )[0]["relationship_id"]
            for start in ("2019-01-01", "2023-02-01")
        }
        assert len(ids) == 2


_OPEN_META = {
    "positionIdentity": "open",
    "startTime": "980.0",
    "sourceAssetId": "src-1",
    "hourAssetId": "hour-1",
    "live": True,
}


def _stored_open_row(metadata: dict) -> dict:
    return {
        "relationship_id": "rel-open",
        "relationship_type": "memberOf",
        "source_id": "e-src",
        "source_type": "person",
        "target_id": "e-tgt",
        "target_type": "organization",
        "metadata": metadata,
    }


class TestOpenIdentityInPlaceUpdate:
    """an open link's end and liveness are rewritten on the same row."""

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    def test_a_moved_end_updates_the_row_and_emits_relationship_updated(
        self, mock_repo, mock_publish
    ):
        from decimal import Decimal

        from domain.events import RelationshipUpdated
        from routes.relationship_linker import link_entity

        _configure(
            mock_repo,
            reltype_row=_reltype_row(),
            target=_entity("e-tgt", "organization"),
        )
        # Stored with Decimal, as DynamoDB returns it.
        mock_repo.get_relationship.return_value = _stored_open_row(
            {**_OPEN_META, "startTime": "980.0", "confidence": Decimal("0.5")}
        )
        new_meta = {**_OPEN_META, "endTime": "1250.5", "live": False, "confidence": 0.5}
        mock_repo.update_relationship_metadata.return_value = _stored_open_row(new_meta)

        forward, created = link_entity(
            _TENANT, _USER, source_id="e-src", source_type="person", link=_link(metadata=new_meta)
        )

        assert created is False
        assert forward["metadata"]["endTime"] == "1250.5"
        mock_repo.create_relationship.assert_not_called()
        kwargs = mock_repo.update_relationship_metadata.call_args.kwargs
        # The stored link is handed over whole, so both endpoint copies are rewritten.
        assert kwargs["link"]["relationship_id"] == "rel-open"
        assert kwargs["metadata"] == new_meta
        event = mock_publish.call_args.args[0]
        assert isinstance(event, RelationshipUpdated)
        assert (event.end_time, event.live, event.source_type) == ("1250.5", False, "person")

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    def test_a_replay_with_the_same_metadata_writes_nothing(self, mock_repo, mock_publish):
        from decimal import Decimal

        from routes.relationship_linker import link_entity

        _configure(mock_repo, reltype_row=_reltype_row(), target=_entity("e-tgt", "organization"))
        mock_repo.get_relationship.return_value = _stored_open_row(
            {**_OPEN_META, "confidence": Decimal("0.5")}
        )

        link_entity(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={**_OPEN_META, "confidence": 0.5}),
        )

        mock_repo.update_relationship_metadata.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    def test_a_closed_link_is_never_rewritten(self, mock_repo, mock_publish):
        from routes.relationship_linker import link_entity

        _configure(mock_repo, reltype_row=_reltype_row(), target=_entity("e-tgt", "organization"))
        mock_repo.get_relationship.return_value = _stored_open_row({"confidence": 0.9})

        link_entity(
            _TENANT,
            _USER,
            source_id="e-src",
            source_type="person",
            link=_link(metadata={"confidence": 0.1}),
        )

        mock_repo.update_relationship_metadata.assert_not_called()
        mock_publish.assert_not_called()

    def test_an_open_link_without_its_identity_fields_is_a_validation_error(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="hourAssetId"):
            _link(metadata={k: v for k, v in _OPEN_META.items() if k != "hourAssetId"})
