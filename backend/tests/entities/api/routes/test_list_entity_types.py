"""Unit tests for GET /entities/types route.

Tests cover:
- The catalog is built purely from projected rows: the reserved SYSTEM
  partition + the caller's tenant partition (no hardcoded defaults).
- A Viewer-style caller sees the system 'person' type even with no tenant types.
- Tenant rows are merged in; deprecated tenant rows excluded; system wins.
- The response is camelCase (``convert_case=False`` + ``by_alias`` dump).

The route is registered before ``GET /entities/<entity_id>`` (see handler
import order), so a 200 with the type-catalog shape also confirms the literal
``/entities/types`` path wins over the ``<entity_id>`` matcher.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration with the resolver
import pytest
from infra.repositories import SYSTEM_TENANT_ID


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _make_apigw_event(*, tenant_id: str = "tenant-1", user_id: str = "user-123") -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities/types",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": tenant_id, "sub": user_id}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _row(
    *,
    slug: str,
    display_name: str,
    origin: str,
    plural: str | None = None,
    status: str = "active",
    schema_id: str | None = None,
    **presentation: str,
) -> dict:
    """Build a DynamoDB entity-type projection row as the repository returns it.

    ``**presentation`` takes the projected Presentation Block columns
    (``title_field`` / ``subtitle_field`` / ``thumbnail_field`` / ``color``) as
    the flat row attributes the projection worker actually writes — so a fixture
    cannot accidentally pin a nested storage shape that does not exist.
    """
    return {
        "entity_type_id": slug,
        "display_name": display_name,
        "plural_display_name": plural or display_name,
        "origin": origin,
        "status": status,
        "source_schema_id": schema_id or f"sch-{slug}",
        **presentation,
    }


_PERSON = _row(slug="person", display_name="Person", origin="system", schema_id="sch-system-person")


def _partitioned(system_rows: list[dict], tenant_rows: list[dict]):
    """side_effect mapping list_entity_types(tenant_id) → rows for that partition."""

    def _impl(tenant_id: str):
        return list(system_rows) if tenant_id == SYSTEM_TENANT_ID else list(tenant_rows)

    return _impl


class TestSystemPartition:
    """The system 'person' type comes from the reserved SYSTEM partition."""

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_system_person_returned_with_no_tenant_types(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned([_PERSON], [])

        response = handler(_make_apigw_event(), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert [i["id"] for i in items] == ["person"]
        assert items[0]["origin"] == "system"

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_reads_system_and_tenant_partitions(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned([_PERSON], [])

        handler(_make_apigw_event(tenant_id="tenant-1"), lambda_context)

        called = {c.args[0] for c in mock_repo.list_entity_types.call_args_list}
        assert called == {SYSTEM_TENANT_ID, "tenant-1"}

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_response_items_are_camelcase(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned([_PERSON], [])

        response = handler(_make_apigw_event(), lambda_context)

        item = json.loads(response["body"])["data"]["items"][0]
        for key in ("id", "displayName", "pluralDisplayName", "icon", "origin", "status"):
            assert key in item


class TestTenantTypes:
    """Tenant-projected rows are merged with the system partition."""

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_tenant_type_is_included(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_PERSON],
            [
                _row(
                    slug="character", display_name="Character", origin="tenant", plural="Characters"
                )
            ],
        )

        response = handler(_make_apigw_event(), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        by_id = {i["id"]: i for i in items}
        assert set(by_id) == {"person", "character"}
        assert by_id["character"]["origin"] == "tenant"
        assert by_id["character"]["pluralDisplayName"] == "Characters"

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_deprecated_tenant_row_excluded(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_PERSON],
            [
                _row(
                    slug="character", display_name="Character", origin="tenant", status="deprecated"
                )
            ],
        )

        response = handler(_make_apigw_event(), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        assert "character" not in {i["id"] for i in items}

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_rows_without_type_id_are_skipped(self, mock_ctx, mock_repo, lambda_context):
        """A malformed projection row (no entity_type_id) is ignored, not 500."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_PERSON], [{"display_name": "Orphan"}]
        )

        response = handler(_make_apigw_event(), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert [i["id"] for i in items] == ["person"]


class TestPresentationBlockProjection:
    """The Presentation Block reaches the entity plane.

    Before this the endpoint carried ``icon`` only, and the Capabilities Contract
    exposed a single derived scalar (``displayField``) — so the entity page had no
    way to pre-bind title / subtitle / thumbnail from the type. These rows pin the
    shape the renderer reads, including the ``null`` that its "no Block → fall
    back to type-name identity" branch keys off.
    """

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_full_block_is_exposed_as_a_nested_camelcase_object(
        self, mock_ctx, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [
                _row(
                    slug="person",
                    display_name="Person",
                    origin="system",
                    title_field="name",
                    subtitle_field="role",
                    thumbnail_field="headshot",
                    color="blue",
                )
            ],
            [],
        )

        response = handler(_make_apigw_event(), lambda_context)

        item = json.loads(response["body"])["data"]["items"][0]
        assert item["presentation"] == {
            "titleField": "name",
            "subtitleField": "role",
            "thumbnailField": "headshot",
            "color": "blue",
            # The fifth field. Absent from the row here, so it reads as the
            # empty list — "this type named no summary columns", which is a real answer
            # and distinct from having no Block at all.
            "listColumns": [],
            # The geo display role; absent from the row.
            "geoField": None,
            "fieldDisplay": [],
            # No field summary on the row: no formats, never a guess.
            "fieldFormats": {},
            "unnamedKeys": "more",
        }

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_partial_block_carries_nulls_for_the_roles_it_omits(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """A partial block is still a block — one null field, not a null block."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_row(slug="person", display_name="Person", origin="system", title_field="name")], []
        )

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation["titleField"] == "name"
        assert presentation["subtitleField"] is None
        assert presentation["thumbnailField"] is None
        assert presentation["color"] is None

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_a_type_with_no_block_serializes_presentation_null(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """The fallback signal: ONE null, not four absent keys.

        Four absent keys would be indistinguishable from a block whose roles all
        happen to be unset, and the renderer's type-name-identity fallback would
        have nothing to branch on.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned([_PERSON], [])

        response = handler(_make_apigw_event(), lambda_context)

        item = json.loads(response["body"])["data"]["items"][0]
        assert "presentation" in item
        assert item["presentation"] is None

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_color_only_block_is_still_a_block(self, mock_ctx, mock_repo, lambda_context):
        """The empty→null collapse must key on ALL four fields, not the pointers.

        Collapsing on the three field-role pointers alone would erase a
        colour-only block, which is a legal Presentation Block (every field is
        optional).
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_row(slug="person", display_name="Person", origin="system", color="teal")], []
        )

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation is not None
        assert presentation["color"] == "teal"

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_list_columns_is_exposed_and_facet_order_is_not(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """The block's shape, restated for the Entities-surface card.

        ``listColumns`` was withheld until it had a consumer — the Entities-surface
        card is that consumer, so it ships now. ``facetOrder`` is still withheld, and for a
        different reason that has not changed: it is the SEARCH plane's fact and
        the Search service already consumes it there, so projecting it here
        would be a second copy with no reader.

        Asserted as an EXACT key set in both directions. A subset check would pass while
        ``facetOrder`` leaked in, and that is the half of this rule nothing else guards.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_entity_types.side_effect = _partitioned(
            [_row(slug="person", display_name="Person", origin="system", color="blue")], []
        )

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert set(presentation) == {
            "titleField",
            "subtitleField",
            "thumbnailField",
            "color",
            "listColumns",
            "geoField",
            "fieldDisplay",
            "fieldFormats",
            "unnamedKeys",
        }

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_field_formats_are_projected_from_the_field_summary(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """A card formats a value by its field's type and unit, which the row's summary holds."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        row = _row(slug="asset-file", display_name="File", origin="system", color="blue")
        row["fields"] = [
            {"name": "weight", "type": "integer", "unit": "bytes", "display_name": "Weight"},
            {"name": "label", "type": "string", "display_name": "Label"},
            {
                "name": "state",
                "type": "enum",
                "display_name": "State",
                "value_names": {"human_confirmed": {"en": "Confirmed", "fr": "Confirmé"}},
            },
        ]
        mock_repo.list_entity_types.side_effect = _partitioned([row], [])

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation["fieldFormats"] == {
            "weight": {"type": "integer", "unit": "bytes", "valueNames": {}},
            "label": {"type": "string", "unit": None, "valueNames": {}},
            "state": {
                "type": "enum",
                "unit": None,
                # The values are stored values: never converted to camelCase.
                "valueNames": {"human_confirmed": {"en": "Confirmed", "fr": "Confirmé"}},
            },
        }

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_the_authored_column_order_survives_the_read(self, mock_ctx, mock_repo, lambda_context):
        """Order is the only thing this field says.

        The card renders the first N columns in the author's order, so a read that sorted
        or de-duplicated would silently re-author the type's decision. Chosen to be
        NON-alphabetical on purpose: a sort would look correct against
        ``["a", "b", "c"]``.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        row = _row(slug="person", display_name="Person", origin="system")
        row["list_columns"] = ["role", "aliases", "name"]
        mock_repo.list_entity_types.side_effect = _partitioned([row], [])

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation["listColumns"] == ["role", "aliases", "name"]

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_a_block_carrying_only_columns_is_still_a_block(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """``presentation: null`` means "this type has no Block", and a type that named
        its summary columns and nothing else HAS one.

        The surface's "no Block → generic type-name identity" branch keys off that null, so
        collapsing this row to ``None`` would render the generic card for a type that had
        in fact been configured.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        row = _row(slug="person", display_name="Person", origin="system")
        row["list_columns"] = ["role"]
        mock_repo.list_entity_types.side_effect = _partitioned([row], [])

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation is not None
        assert presentation["listColumns"] == ["role"]

    @patch("routes.list_entity_types._repository")
    @patch("routes.list_entity_types.get_current_context")
    def test_a_malformed_column_list_is_dropped_rather_than_passed_through(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """Each entry is used as a BINDING PATH by the card.

        A non-string resolves to nothing while still occupying one of the three columns —
        a blank cell where the author asked for a value. Dropped at the read rather than
        left for the surface, which cannot tell a bad row from an absent one. A row written
        before this field existed has no key at all, which is the same outcome.
        """
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        row = _row(slug="person", display_name="Person", origin="system", color="blue")
        row["list_columns"] = ["role", "", None, 7, {"nested": True}, "name"]
        mock_repo.list_entity_types.side_effect = _partitioned([row], [])

        response = handler(_make_apigw_event(), lambda_context)

        presentation = json.loads(response["body"])["data"]["items"][0]["presentation"]
        assert presentation["listColumns"] == ["role", "name"]
