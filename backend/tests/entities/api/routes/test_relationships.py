"""Route-level tests for the entity relationship endpoints + inline-on-create.

Confirms HTTP wiring + error→status mapping for:
- POST   /entities/{id}/relationships        (201 + RelationshipCreated; 422 SCHEMA-023)
- GET    /entities/{id}/relationships         (list both directions)
- DELETE /entities/{id}/relationships/{relId} (204 + RelationshipDeleted; 404)
- POST   /entities  with relationships[]      (entity + inline link in one call)

Enforcement depth lives in test_relationship_linker / domain tests; these assert
the routes are registered and the domain errors surface with the right status.

"""

import json
from unittest.mock import ANY, MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

from tests._support.activity import committing


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _reltype_row(cardinality="many_to_one", target_types=None) -> dict:
    return {
        "relationship_type_id": "memberOf",
        "display_name": "Member Of",
        "reverse_label": "hasMember",
        "source_types": ["person"],
        "target_types": target_types if target_types is not None else ["organization"],
        "cardinality": cardinality,
        "allow_circular": False,
        "origin": "tenant",
        "status": "active",
        "source_schema_id": "sch-memberOf",
    }


def _entity(eid, etype):
    return {"entity_id": eid, "entity_type_id": etype, "status": "active"}


class TestCreateRelationshipRoute:
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_post_creates_link_201(self, mock_ctx, mock_link_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: {
            "e-src": _entity("e-src", "person"),
            "e-tgt": _entity("e-tgt", "organization"),
        }.get(eid)
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "relationship_type": "memberOf",
                "source_id": "e-src",
                "target_id": "e-tgt",
                "direction": "outgoing",
            },
        )

        response = handler(
            _event(
                "POST",
                "/entities/e-src/relationships",
                body={"relationshipType": "memberOf", "targetEntityId": "e-tgt"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201
        data = json.loads(response["body"])["data"]
        assert data["relationshipId"] == "rel-1"
        assert data["relationshipType"] == "memberOf"
        mock_publish.assert_called_once()
        # A link made by a person is stamped with the person and both endpoints.
        stamp = mock_link_repo.create_relationship.call_args.kwargs["provenance"]
        assert stamp["origin"] == "user" and stamp["actor"] == {"kind": "user", "id": "user-1"}
        assert stamp["derivedFrom"] == [
            {"kind": "entity", "id": "e-src"},
            {"kind": "entity", "id": "e-tgt"},
        ]
        assert mock_publish.call_args[0][0].provenance == stamp

    @patch("routes._provenance._execution_verifier")
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_run_made_link_is_stamped_with_the_writer_run_and_contributions(
        self, mock_ctx, mock_link_repo, mock_publish, mock_verifier, lambda_context
    ):
        """The lower-thirds case: a relationship materialised from two prompts'
        output carries both contributions, and the verified pipeline as actor."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", principal_id="svc"
        )
        mock_link_repo.get_relationship.return_value = None
        mock_verifier.verify.return_value = MagicMock(
            writer_run={
                "executionId": "exec-1",
                "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "Lower Thirds"},
                "node": {
                    "kind": "node",
                    "id": "materialize-entity-graph",
                    "nameAtWrite": "materialize-entity-graph",
                },
            }
        )
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: {
            "e-src": _entity("e-src", "person"),
            "e-tgt": _entity("e-tgt", "organization"),
        }.get(eid)
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "relationship_type": "memberOf",
                "source_id": "e-src",
                "target_id": "e-tgt",
                "direction": "outgoing",
            },
        )
        model = {
            "kind": "model",
            "id": "m",
            "coordinate": "bedrock/claude",
            "nameAtWrite": "Claude",
        }
        response = handler(
            _event(
                "POST",
                "/entities/e-src/relationships",
                body={
                    "relationshipType": "memberOf",
                    "targetEntityId": "e-tgt",
                    "producedBy": {
                        "runId": "nr-1",
                        "contributions": [
                            {
                                "role": "interview-extraction",
                                "invocationId": "inv-1",
                                "model": model,
                                "prompt": {
                                    "kind": "prompt",
                                    "id": "01M3DIALOGUE",
                                    "version": 1,
                                    "nameAtWrite": "Dialogue",
                                },
                            },
                            {
                                "role": "on-screen-text",
                                "invocationId": "inv-2",
                                "model": model,
                                "prompt": {
                                    "kind": "prompt",
                                    "id": "01M3LOWERTHIRD",
                                    "version": 1,
                                    "nameAtWrite": "Lower Third",
                                },
                            },
                        ],
                    },
                },
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]
        mock_verifier.verify.assert_called_once_with("tenant-1", "nr-1")
        stamp = mock_link_repo.create_relationship.call_args.kwargs["provenance"]
        assert stamp["origin"] == "pipeline" and stamp["actor"] == {
            "kind": "pipeline",
            "id": "pipe-1",
        }
        assert stamp["writerRun"]["nodeRunId"] == "nr-1"
        assert sorted(c["prompt"]["id"] for c in stamp["contributions"]) == [
            "01M3DIALOGUE",
            "01M3LOWERTHIRD",
        ]

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_post_endpoint_violation_422_schema_023(
        self, mock_ctx, mock_link_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        # target is a person, but memberOf requires target=organization → SCHEMA-023
        mock_link_repo.get.side_effect = lambda t, eid: {
            "e-src": _entity("e-src", "person"),
            "e-tgt": _entity("e-tgt", "person"),
        }.get(eid)

        response = handler(
            _event(
                "POST",
                "/entities/e-src/relationships",
                body={"relationshipType": "memberOf", "targetEntityId": "e-tgt"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "SCHEMA-023"
        mock_publish.assert_not_called()

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_post_source_not_found_404(
        self, mock_ctx, mock_link_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.get.return_value = None  # source missing

        response = handler(
            _event(
                "POST",
                "/entities/missing/relationships",
                body={"relationshipType": "memberOf", "targetEntityId": "e-tgt"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 404


class TestListRelationshipsRoute:
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_get_lists_relationships(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.page_relationships_with_merged.return_value = (
            [
                {
                    "relationship_id": "rel-1",
                    "relationship_type": "memberOf",
                    "source_id": "e-src",
                    "target_id": "e-tgt",
                    "direction": "outgoing",
                },
            ],
            None,
        )

        response = handler(_event("GET", "/entities/e-src/relationships"), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert items[0]["relationshipId"] == "rel-1"
        assert items[0]["direction"] == "outgoing"
        mock_repo.page_relationships_with_merged.assert_called_once_with(
            "tenant-1",
            "e-src",
            directions=None,
            relationship_type=None,
            counterpart_id=None,
            page_size=500,
            cursor=None,
        )

    @pytest.mark.parametrize(
        ("direction", "kept"),
        [
            ("outgoing", frozenset({"outgoing", "self"})),
            ("incoming", frozenset({"incoming", "self"})),
        ],
    )
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_direction_reads_one_side(self, mock_ctx, mock_repo, direction, kept, lambda_context):
        """collect-entities checks only an entity's outgoing links; a person linked from
        every live hour must not answer with thousands of incoming rows."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.page_relationships_with_merged.return_value = ([], None)
        event = _event("GET", "/entities/e-src/relationships")
        event["queryStringParameters"] = {"direction": direction}

        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        assert mock_repo.page_relationships_with_merged.call_args.kwargs["directions"] == kept

    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_an_unknown_direction_is_a_400(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        event = _event("GET", "/entities/e-src/relationships")
        event["queryStringParameters"] = {"direction": "sideways"}

        response = handler(event, lambda_context)

        assert response["statusCode"] == 400
        mock_repo.page_relationships_with_merged.assert_not_called()

    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_paging_and_filters_reach_the_repository_and_the_cursor_comes_back(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """A 1,718-link organisation answered 504: pageSize was ignored and every
        row was read. The route now pages and passes the filters down."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.page_relationships_with_merged.return_value = ([], "next-page")
        event = _event("GET", "/entities/e-src/relationships")
        event["queryStringParameters"] = {
            "pageSize": "100",
            "cursor": "abc",
            "relationshipType": "affiliated-with",
            "counterpartId": "e-tgt",
        }

        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        pagination = json.loads(response["body"])["data"]["pagination"]
        assert pagination["nextCursor"] == "next-page" and pagination["hasMore"] is True
        mock_repo.page_relationships_with_merged.assert_called_once_with(
            "tenant-1",
            "e-src",
            directions=None,
            relationship_type="affiliated-with",
            counterpart_id="e-tgt",
            page_size=100,
            cursor="abc",
        )

    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_bad_page_size_is_a_400(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        event = _event("GET", "/entities/e-src/relationships")
        event["queryStringParameters"] = {"pageSize": "0"}

        response = handler(event, lambda_context)

        assert response["statusCode"] == 400
        mock_repo.page_relationships_with_merged.assert_not_called()


class TestDeleteRelationshipRoute:
    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_delete_204_and_emits(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "e-src",
                "target_id": "e-tgt",
                "relationship_type": "memberOf",
                "source_type": "person",
                "target_type": "organization",
            },
        )

        response = handler(_event("DELETE", "/entities/e-src/relationships/rel-1"), lambda_context)

        assert response["statusCode"] == 204
        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "RelationshipDeleted"
        # The event carries the deleted edge's fields so the
        # read-plane projector deletes its docs without a read-back.
        assert event.source_id == "e-src"
        assert event.target_id == "e-tgt"
        assert event.relationship_type == "memberOf"
        assert event.source_type == "person"
        assert event.target_type == "organization"

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_delete_404_when_absent(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(mock_publish, lambda *_a, **_k: None)

        response = handler(
            _event("DELETE", "/entities/e-src/relationships/missing"), lambda_context
        )

        assert response["statusCode"] == 404
        mock_publish.assert_not_called()

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_entity_link_delete_never_touches_the_primary(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """The re-point path is asset-sourced only — entity unlinks skip it."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "e-src",
                "target_id": "e-tgt",
                "relationship_type": "memberOf",
                "source_type": "person",
                "target_type": "organization",
            },
        )

        response = handler(_event("DELETE", "/entities/e-src/relationships/rel-1"), lambda_context)

        assert response["statusCode"] == 204
        mock_repo.repoint_primary_asset.assert_not_called()

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_unlinking_the_primary_promotes_the_oldest_remaining_asset(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.return_value = {
            "entity_id": "e-tgt",
            "entity_type_id": "person",
            "status": "active",
            "primary_asset_id": "asset-1",
        }
        mock_repo.list_relationships.return_value = [
            {
                "relationship_id": "rel-3",
                "source_id": "asset-3",
                "source_type": "asset",
                "target_id": "e-tgt",
                "created_at": "2026-03-01T00:00:00+00:00",
            },
            {
                "relationship_id": "rel-2",
                "source_id": "asset-2",
                "source_type": "asset",
                "target_id": "e-tgt",
                "created_at": "2026-02-01T00:00:00+00:00",
            },
        ]

        response = handler(
            _event("DELETE", "/entities/asset-1/relationships/rel-1"), lambda_context
        )

        assert response["statusCode"] == 204
        mock_repo.repoint_primary_asset.assert_called_once_with(
            "tenant-1", "e-tgt", expected_asset_id="asset-1", new_asset_id="asset-2", ctx=ANY
        )

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_stale_listing_containing_the_deleted_link_does_not_promote_it(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """The listing runs AFTER the delete commits, and that Query is eventually
        consistent — so the just-deleted row can still be in it.

        Every other test here returns only survivors, which quietly encodes a
        strong-consistency assumption DynamoDB does not offer. This one returns the
        shape a stale read actually produces: the deleted link still present, and
        OLDEST, so it wins the selection unless excluded. Left unexcluded the
        conditional re-point asks for ``expected == new``, succeeds, and the entity
        points at a link that no longer exists — permanently, because both automatic
        writers refuse to touch a primary they did not set.

        Needs no concurrency. A single unlink and one stale read is enough.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.return_value = {
            "entity_id": "e-tgt",
            "entity_type_id": "person",
            "status": "active",
            "primary_asset_id": "asset-1",
        }
        mock_repo.list_relationships.return_value = [
            # The stale ghost: deleted, but still returned, and the oldest link.
            {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "source_type": "asset",
                "target_id": "e-tgt",
                "created_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "relationship_id": "rel-2",
                "source_id": "asset-2",
                "source_type": "asset",
                "target_id": "e-tgt",
                "created_at": "2026-02-01T00:00:00+00:00",
            },
        ]

        response = handler(
            _event("DELETE", "/entities/asset-1/relationships/rel-1"), lambda_context
        )

        assert response["statusCode"] == 204
        # The SURVIVOR, not the asset that was just unlinked.
        mock_repo.repoint_primary_asset.assert_called_once_with(
            "tenant-1", "e-tgt", expected_asset_id="asset-1", new_asset_id="asset-2", ctx=ANY
        )

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_stale_listing_of_only_the_deleted_link_clears_the_primary(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """The bug in its purest form: the entity would point at its own deleted link."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.return_value = {
            "entity_id": "e-tgt",
            "entity_type_id": "person",
            "status": "active",
            "primary_asset_id": "asset-1",
        }
        mock_repo.list_relationships.return_value = [
            {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "source_type": "asset",
                "target_id": "e-tgt",
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        ]

        response = handler(
            _event("DELETE", "/entities/asset-1/relationships/rel-1"), lambda_context
        )

        assert response["statusCode"] == 204
        mock_repo.repoint_primary_asset.assert_called_once_with(
            "tenant-1", "e-tgt", expected_asset_id="asset-1", new_asset_id=None, ctx=ANY
        )

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_unlinking_the_last_asset_clears_the_primary(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.return_value = {
            "entity_id": "e-tgt",
            "primary_asset_id": "asset-1",
            "status": "active",
        }
        mock_repo.list_relationships.return_value = []

        response = handler(
            _event("DELETE", "/entities/asset-1/relationships/rel-1"), lambda_context
        )

        assert response["statusCode"] == 204
        mock_repo.repoint_primary_asset.assert_called_once_with(
            "tenant-1", "e-tgt", expected_asset_id="asset-1", new_asset_id=None, ctx=ANY
        )

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_unlinking_a_non_primary_asset_leaves_the_primary_alone(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-2",
                "source_id": "asset-2",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.return_value = {
            "entity_id": "e-tgt",
            "primary_asset_id": "asset-1",
            "status": "active",
        }

        response = handler(
            _event("DELETE", "/entities/asset-2/relationships/rel-2"), lambda_context
        )

        assert response["statusCode"] == 204
        mock_repo.repoint_primary_asset.assert_not_called()

    @patch("routes.relationships.publish_event", create=True)
    @patch("routes.relationships._repository")
    @patch("routes.relationships.get_current_context")
    def test_repoint_failure_never_fails_the_unlink(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """The unlink is committed; primary bookkeeping is best-effort (204 anyway)."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.delete_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "source_id": "asset-1",
                "target_id": "e-tgt",
                "relationship_type": "depicts",
                "source_type": "asset",
                "target_type": "person",
            },
        )
        mock_repo.get.side_effect = RuntimeError("dynamo hiccup")

        response = handler(
            _event("DELETE", "/entities/asset-1/relationships/rel-1"), lambda_context
        )

        assert response["statusCode"] == 204


class TestInlineRelationshipsOnCreate:
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_create_entity_with_inline_link(
        self,
        mock_ctx,
        mock_create_repo,
        mock_create_publish,
        mock_link_repo,
        mock_link_publish,
        lambda_context,
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        # ``create`` now returns the written item (or None on a conditional-write
        # collision, which is how an idempotent mint converges), so the stub has to
        # return something truthy or the route reads it as "already exists".
        mock_create_repo.create.side_effect = committing(
            mock_create_publish, lambda *_a, **_k: {"entity_id": "e-new"}
        )
        # Link side: resolve type, load target, count, create.
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: (
            _entity("e-tgt", "organization") if eid == "e-tgt" else None
        )
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.side_effect = committing(
            mock_link_publish, lambda *_a, **_k: {"relationship_id": "rel-1"}
        )

        response = handler(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Jane",
                    "relationships": [{"relationshipType": "memberOf", "targetEntityId": "e-tgt"}],
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201
        # Entity was created and the inline link persisted + emitted.
        mock_create_repo.create.assert_called_once()
        mock_create_publish.assert_called_once()  # EntityCreated
        mock_link_repo.create_relationship.assert_called_once()
        mock_link_publish.assert_called_once()  # RelationshipCreated

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_inline_link_validation_failure_blocks_entity_creation(
        self,
        mock_ctx,
        mock_create_repo,
        mock_create_publish,
        mock_link_repo,
        mock_link_publish,
        lambda_context,
    ):
        """A bad inline link fails the request BEFORE the entity is written."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        # target is a person → memberOf endpoint violation (needs organization)
        mock_link_repo.get.side_effect = lambda t, eid: (
            _entity("e-tgt", "person") if eid == "e-tgt" else None
        )

        response = handler(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Jane",
                    "relationships": [{"relationshipType": "memberOf", "targetEntityId": "e-tgt"}],
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "SCHEMA-023"
        # Up-front validation means NO entity write + NO events.
        mock_create_repo.create.assert_not_called()
        mock_create_publish.assert_not_called()
        mock_link_repo.create_relationship.assert_not_called()


# ---------------------------------------------------------------------------
# Kind-aware endpoint constraints at link time
# ---------------------------------------------------------------------------


def _flagged_for_row() -> dict:
    """A tenant contract only a field constraint can express: both ends are ``person``.

    No SEEDED contract narrows by kind since ``portrays`` was retired (a character is
    its own type now, so ``depicts`` pairs say what the kind constraint used to). The
    mechanism is generic and a tenant may author one: an identified human flags a
    recurring face nobody has named yet.
    """
    return {
        "relationship_type_id": "flagged-for",
        "display_name": "Flagged for",
        "reverse_label": "flags",
        "source_types": ["person"],
        "target_types": ["person"],
        "cardinality": "many_to_many",
        "allow_circular": False,
        "endpoint_constraints": {
            "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
            "target": {
                "entity_type_id": "person",
                "fields": {"identityKind": ["unknown_recurring_identity"]},
            },
        },
        "origin": "tenant",
        "status": "active",
        "source_schema_id": "sch-tenant-relationship-flagged-for",
    }


def _person(eid, kind=None):
    item = {"entity_id": eid, "entity_type_id": "person", "status": "active"}
    if kind is not None:
        item["identity_kind"] = kind
    return item


class TestKindConstraintsAtLinkTime:
    """A same-type contract is the case type-level endpoints cannot express.

    Both endpoints are ``person`` (identity kind is a FIELD, not an entity type),
    so ``source_types``/``target_types`` admit human → human. Only the field
    constraint distinguishes the two ends.
    """

    @staticmethod
    def _wire(mock_link_repo, source, target):
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_flagged_for_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: {
            source["entity_id"]: source,
            target["entity_id"]: target,
        }.get(eid)
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.return_value = {
            "relationship_id": "rel-1",
            "relationship_type": "flagged-for",
            "source_id": source["entity_id"],
            "target_id": target["entity_id"],
            "direction": "outgoing",
        }

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_human_to_unnamed_face_is_created(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        self._wire(
            mock_link_repo,
            _person("e-reviewer", "human_person"),
            _person("e-face", "unknown_recurring_identity"),
        )

        response = handler(
            _event(
                "POST",
                "/entities/e-reviewer/relationships",
                body={"relationshipType": "flagged-for", "targetEntityId": "e-face"},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_human_to_human_is_422_although_both_types_are_person(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        self._wire(
            mock_link_repo,
            _person("e-reviewer", "human_person"),
            _person("e-other", "human_person"),
        )

        response = handler(
            _event(
                "POST",
                "/entities/e-reviewer/relationships",
                body={"relationshipType": "flagged-for", "targetEntityId": "e-other"},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 422
        assert "SCHEMA-023" in response["body"]
        mock_link_repo.create_relationship.assert_not_called()

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_an_identity_with_no_kind_cannot_be_the_constrained_source(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        self._wire(
            mock_link_repo, _person("e-reviewer"), _person("e-face", "unknown_recurring_identity")
        )

        response = handler(
            _event(
                "POST",
                "/entities/e-reviewer/relationships",
                body={"relationshipType": "flagged-for", "targetEntityId": "e-face"},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 422

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_an_unconstrained_contract_reads_no_extra_entity(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        """The constraint check is skipped entirely when the contract carries none,
        so the common link keeps its current read count."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        gets: list[str] = []

        def _get(_t, eid):
            gets.append(eid)
            return {
                "e-src": _entity("e-src", "person"),
                "e-tgt": _entity("e-tgt", "organization"),
            }.get(eid)

        mock_link_repo.get.side_effect = _get
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.side_effect = committing(
            _publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "relationship_type": "memberOf",
                "source_id": "e-src",
                "target_id": "e-tgt",
                "direction": "outgoing",
            },
        )

        response = handler(
            _event(
                "POST",
                "/entities/e-src/relationships",
                body={"relationshipType": "memberOf", "targetEntityId": "e-tgt"},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201
        # The route loads the source once (for its type) and the linker the target
        # once. No third read.
        assert gets == ["e-src", "e-tgt"]


class TestPortraysOnInlineCreate:
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.create_entity.get_current_context")
    def test_inline_link_is_validated_against_the_PROSPECTIVE_source(
        self, mock_ctx, mock_link_repo, _lpub, mock_repo, _cpub, lambda_context
    ):
        """The source does not exist yet, so the constraint is checked against the
        entity about to be written. Falling back to a read would 404 on a link to
        the very entity being created."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_flagged_for_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: (
            _person("e-face", "unknown_recurring_identity") if eid == "e-face" else None
        )
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.return_value = {
            "relationship_id": "rel-1",
            "relationship_type": "flagged-for",
            "source_id": "e-new",
            "target_id": "e-face",
            "direction": "outgoing",
        }
        mock_repo.create.side_effect = lambda item, **_: item

        response = handler(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Some Reviewer",
                    "identityKind": "human_person",
                    "relationships": [
                        {"relationshipType": "flagged-for", "targetEntityId": "e-face"}
                    ],
                },
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201
        mock_link_repo.create_relationship.assert_called_once()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.create_entity.get_current_context")
    def test_a_bad_inline_link_fails_before_the_entity_is_written(
        self, mock_ctx, mock_link_repo, _lpub, mock_repo, _cpub, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_flagged_for_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: (
            _person("e-face", "unknown_recurring_identity") if eid == "e-face" else None
        )

        response = handler(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Person 7",
                    # An unnamed face cannot be the flagger.
                    "identityKind": "unknown_recurring_identity",
                    "relationships": [
                        {"relationshipType": "flagged-for", "targetEntityId": "e-face"}
                    ],
                },
            ),
            lambda_context,
        )
        assert response["statusCode"] == 422
        mock_repo.create.assert_not_called()


# ---------------------------------------------------------------------------
# Endpoint PAIRS at link time
# ---------------------------------------------------------------------------


def _depicts_row() -> dict:
    return {
        "relationship_type_id": "depicts",
        "display_name": "Depicts",
        "reverse_label": "depictedBy",
        "source_types": ["location"],
        "target_types": ["narrative-location"],
        "cardinality": "many_to_many",
        "allow_circular": False,
        "endpoint_constraints": {},
        "endpoint_pairs": [
            {
                "source": "location",
                "target": "narrative-location",
                "edge_values": {"depictionType": "depiction"},
            }
        ],
        "origin": "system",
        "status": "active",
        "source_schema_id": "sch-system-relationship-depicts",
    }


class TestDepictsStampsItsPairAtLinkTime:
    """A real location stands in for a story place; the pairing decides depictionType."""

    @staticmethod
    def _wire(mock_link_repo):
        stage = {"entity_id": "e-stage", "entity_type_id": "location", "status": "active"}
        house = {"entity_id": "e-house", "entity_type_id": "narrative-location", "status": "active"}
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_depicts_row()] if t == "SYSTEM" else []
        )
        mock_link_repo.get.side_effect = lambda t, eid: {"e-stage": stage, "e-house": house}.get(
            eid
        )
        mock_link_repo.count_relationships_of_type.return_value = 0
        mock_link_repo.get_relationship.return_value = None
        mock_link_repo.create_relationship.side_effect = lambda tenant_id, **kw: {
            "relationship_id": kw["relationship_id"],
            "relationship_type": kw["relationship_type"],
            "source_id": kw["source_id"],
            "target_id": kw["target_id"],
            "metadata": kw["metadata"],
            "direction": "outgoing",
        }

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_the_platform_stamps_the_depiction_type(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-stage/relationships",
                body={
                    "relationshipType": "depicts",
                    "targetEntityId": "e-house",
                    "metadata": {"depictionScope": "interior", "startDate": "2009-04-01"},
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201, response["body"]
        written = mock_link_repo.create_relationship.call_args.kwargs["metadata"]
        assert written == {
            "depictionScope": "interior",
            "startDate": "2009-04-01",
            "depictionType": "depiction",
        }

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_writer_contradicting_the_pair_is_refused(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-stage/relationships",
                body={
                    "relationshipType": "depicts",
                    "targetEntityId": "e-house",
                    "metadata": {"depictionType": "portrayal"},
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert "SCHEMA-023" in response["body"]
        mock_link_repo.create_relationship.assert_not_called()

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_story_place_cannot_depict_a_real_one(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        """Direction is production → narrative; the reverse is not a depiction."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-house/relationships",
                body={"relationshipType": "depicts", "targetEntityId": "e-stage"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert "SCHEMA-023" in response["body"]


# ---------------------------------------------------------------------------
# Edge values against the contract at link time
# ---------------------------------------------------------------------------


def _depicts_row_with_fields() -> dict:
    row = _depicts_row()
    row["fields"] = [
        {
            "name": "depictionType",
            "type": "enum",
            "allowed_values": ["depiction", "portrayal"],
            "editable": False,
            "system_defined": True,
        },
        {
            "name": "depictionScope",
            "type": "enum",
            "allowed_values": ["exterior", "interior", "establishing", "aerial", "full"],
        },
        {"name": "startDate", "type": "date"},
        {"name": "endDate", "type": "date"},
        {"name": "note", "type": "string"},
    ]
    return row


class TestEdgeValuesMeetTheirContract:
    """The contract's field summary rides its RELTYPE# row, so the link path refuses a value
    outside a closed vocabulary — or a date that is not one — at no extra read."""

    @staticmethod
    def _wire(mock_link_repo):
        TestDepictsStampsItsPairAtLinkTime._wire(mock_link_repo)
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_depicts_row_with_fields()] if t == "SYSTEM" else []
        )

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_scope_outside_the_vocabulary_is_refused(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-stage/relationships",
                body={
                    "relationshipType": "depicts",
                    "targetEntityId": "e-house",
                    "metadata": {"depictionScope": "other"},
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422, response["body"]
        assert "ENT_EDGE_METADATA_INVALID" in response["body"]
        assert "depictionScope" in response["body"]
        mock_link_repo.create_relationship.assert_not_called()

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_period_that_is_not_a_date_is_refused(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-stage/relationships",
                body={
                    "relationshipType": "depicts",
                    "targetEntityId": "e-house",
                    "metadata": {"startDate": "the summer shoot"},
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert "startDate" in response["body"]

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_declared_values_and_platform_anchors_link(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        self._wire(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-stage/relationships",
                body={
                    "relationshipType": "depicts",
                    "targetEntityId": "e-house",
                    "metadata": {
                        "depictionScope": "exterior",
                        "startDate": "2009",
                        "endDate": "2017-06",
                        "note": "call-sheet-12",
                    },
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201, response["body"]
        written = mock_link_repo.create_relationship.call_args.kwargs["metadata"]
        assert written["depictionScope"] == "exterior"
        assert written["note"] == "call-sheet-12"


# ---------------------------------------------------------------------------
# Keys the relationship type does not declare
# ---------------------------------------------------------------------------


def _participant_row(*, with_fields: bool = True) -> dict:
    """``has-participant`` as its ``RELTYPE#`` row projects it: role is a declared field."""
    row = {
        "relationship_type_id": "has-participant",
        "display_name": "Participants",
        "reverse_label": "Participated In",
        "source_types": ["interview"],
        "target_types": ["person"],
        "cardinality": "many_to_many",
        "allow_circular": False,
        "origin": "system",
        "status": "active",
        "source_schema_id": "sch-has-participant",
    }
    if with_fields:
        row["fields"] = [
            {"name": "confidence", "type": "number"},
            {"name": "note", "type": "string"},
            {"name": "role", "type": "string"},
        ]
    return row


def _wire_participant(mock_link_repo, *, with_fields: bool = True) -> None:
    mock_link_repo.list_relationship_types.side_effect = lambda t: (
        [_participant_row(with_fields=with_fields)] if t == "SYSTEM" else []
    )
    mock_link_repo.get.side_effect = lambda t, eid: {
        "e-interview": _entity("e-interview", "interview"),
        "e-jane": _entity("e-jane", "person"),
    }.get(eid)
    mock_link_repo.count_relationships_of_type.return_value = 0
    mock_link_repo.get_relationship.return_value = None
    mock_link_repo.create_relationship.side_effect = lambda tenant_id, **kw: {
        "relationship_id": kw["relationship_id"],
        "relationship_type": kw["relationship_type"],
        "source_id": kw["source_id"],
        "target_id": kw["target_id"],
        "metadata": kw["metadata"],
        "direction": "outgoing",
    }


def _link_body(metadata: dict) -> dict:
    return {"relationshipType": "has-participant", "targetEntityId": "e-jane", "metadata": metadata}


class TestUnknownEdgeKeysAreRefused:
    """``rol`` for ``role`` used to be stored silently and show an empty Role cell."""

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_typo_is_refused_naming_the_key_and_what_is_accepted(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        _wire_participant(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-interview/relationships",
                body=_link_body({"rol": "Host"}),
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422, response["body"]
        error = json.loads(response["body"])["error"]
        assert error["code"] == "ENT_EDGE_METADATA_INVALID"
        assert "'rol'" in error["message"]
        assert "role" in error["message"] and "confidence" in error["message"]
        mock_link_repo.create_relationship.assert_not_called()

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_declared_and_platform_keys_link(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        _wire_participant(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities/e-interview/relationships",
                body=_link_body(
                    {"role": "Host", "startTime": "00:01:02.000", "evidenceModality": "voice"}
                ),
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201, response["body"]

    @patch("routes.relationship_linker.publish_event")
    @patch("routes.relationship_linker._repository")
    @patch("routes.relationships.get_current_context")
    def test_a_type_whose_contract_is_unknown_is_not_judged(
        self, mock_ctx, mock_link_repo, _publish, lambda_context
    ):
        """A row projected with no field summary must not refuse a link."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        _wire_participant(mock_link_repo, with_fields=False)

        response = handler(
            _event(
                "POST",
                "/entities/e-interview/relationships",
                body=_link_body({"rol": "Host"}),
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201, response["body"]

    @patch("routes.relationship_linker.publish_event", create=True)
    @patch("routes.relationship_linker._repository")
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_an_inline_link_with_an_unknown_key_blocks_entity_creation(
        self,
        mock_ctx,
        mock_create_repo,
        mock_create_publish,
        mock_link_repo,
        mock_link_publish,
        lambda_context,
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="SYSTEM", user_id="user-1")
        _wire_participant(mock_link_repo)

        response = handler(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "interview",
                    "name": "Morning interview",
                    "relationships": [_link_body({"rol": "Host"})],
                },
            ),
            lambda_context,
        )

        assert response["statusCode"] == 422, response["body"]
        error = json.loads(response["body"])["error"]
        assert error["code"] == "ENT_EDGE_METADATA_INVALID"
        assert "'rol'" in error["message"]
        mock_create_repo.create.assert_not_called()
        mock_link_repo.create_relationship.assert_not_called()
