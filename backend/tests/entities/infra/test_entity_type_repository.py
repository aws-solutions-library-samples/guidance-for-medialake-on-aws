"""Unit tests for EntityRepository entity-type projection methods.

Verifies the DynamoDB key layout for the entity-type catalog rows (PK rooted
at the tenant, SK prefixed ``ENTITYTYPE#{schema_id}``), the upsert defaults,
delete keying, and the paginated list Query. ``_table()`` is mocked so these
run without AWS.

"""

from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_table():
    table = MagicMock()
    with patch("infra.repositories._control", return_value=table):
        yield table


_TENANT = "tenant-abc"


class TestUpsertEntityType:
    def test_writes_tenant_rooted_row_with_entitytype_sk(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-character",
            slug="character",
            display_name="Character",
            plural_display_name="Characters",
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == f"TENANT#{_TENANT}"
        # SK uses the ENTITYTYPE# prefix (distinct from the ENTITY# browse prefix).
        assert item["SK"] == "ENTITYTYPE#sch-character"
        assert item["entity_type_id"] == "character"
        assert item["display_name"] == "Character"
        assert item["plural_display_name"] == "Characters"
        assert item["origin"] == "tenant"
        assert item["source_schema_id"] == "sch-character"
        assert item["status"] == "active"

    def test_plural_defaults_to_display_name(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT, "sch-x", slug="vehicle", display_name="Vehicle"
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["plural_display_name"] == "Vehicle"

    def test_presentation_bindings_written_when_present(self, mock_table):
        """title/subtitle/thumbnail field-role pointers persist."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-character",
            slug="character",
            display_name="Character",
            title_field="name",
            subtitle_field="role",
            thumbnail_field="headshot",
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["title_field"] == "name"
        assert item["subtitle_field"] == "role"
        assert item["thumbnail_field"] == "headshot"

    def test_color_written_when_present(self, mock_table):
        """The identity hue completes the projected block."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT, "sch-character", slug="character", display_name="Character", color="blue"
        )

        assert mock_table.put_item.call_args.kwargs["Item"]["color"] == "blue"

    def test_absent_bindings_are_not_written(self, mock_table):
        """Written-when-present, like icon — no None/empty keys on the row."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT, "sch-x", slug="vehicle", display_name="Vehicle"
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert "title_field" not in item
        assert "subtitle_field" not in item
        assert "thumbnail_field" not in item
        assert "color" not in item

    def test_origin_defaults_to_tenant_and_is_overridable(self, mock_table):
        from infra.repositories import EntityRepository

        repo = EntityRepository()
        repo.upsert_entity_type(_TENANT, "sch-x", slug="vehicle", display_name="Vehicle")
        assert mock_table.put_item.call_args.kwargs["Item"]["origin"] == "tenant"

        repo.upsert_entity_type(
            "SYSTEM", "sch-system-person", slug="person", display_name="Person", origin="system"
        )
        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == "TENANT#SYSTEM"
        assert item["origin"] == "system"

    def test_sk_prefix_does_not_collide_with_entity_browse(self, mock_table):
        """An entity-type SK must not match the ENTITY# browse begins_with filter."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT, "sch-x", slug="vehicle", display_name="Vehicle"
        )

        sk = mock_table.put_item.call_args.kwargs["Item"]["SK"]
        # "ENTITYTYPE#..." starts with "ENTITY" but NOT with "ENTITY#".
        assert not sk.startswith("ENTITY#")
        assert sk.startswith("ENTITYTYPE#")


class TestRemoveEntityType:
    """Removal leaves a stamped tombstone, because a delete could not stay deleted."""

    def test_a_removal_writes_a_stamped_tombstone_not_a_delete(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().remove_entity_type(
            _TENANT, "sch-character", removed_at="2026-09-17T18:37:04Z"
        )

        mock_table.delete_item.assert_not_called()
        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == f"TENANT#{_TENANT}"
        assert item["SK"] == "ENTITYTYPE#sch-character"
        assert item["removed"] is True
        # Normalised like every other stamp, so the SAME conditional write that refuses a
        # stale projection refuses a redelivered edit that would resurrect this row.
        assert item["source_updated_at"] == "2026-09-17T18:37:04.000000Z"

    def test_a_stale_edit_cannot_resurrect_a_tombstoned_type(self, mock_table):
        """The regression, end to end through the guard.

        An edit emitted while the block was still active carries ``status: active`` and
        passes the consumer's status gate, so the only thing standing between it and a
        recreated row is the tombstone's stamp.
        """
        from botocore.exceptions import ClientError
        from infra.repositories import EntityRepository

        repo = EntityRepository()
        repo.remove_entity_type(_TENANT, "sch-character", removed_at="2026-09-17T18:37:04Z")

        mock_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
        )
        wrote = repo.upsert_entity_type(
            _TENANT,
            "sch-character",
            slug="character",
            display_name="Character",
            source_updated_at="2026-09-17T18:00:00Z",
        )
        assert wrote is False, "an edit older than the removal must not recreate the row"

    def test_a_delayed_removal_does_not_withdraw_a_newer_projection(self, mock_table):
        """The hazard runs both ways, so the tombstone is conditional too.

        A retire delayed behind a legitimate re-publish would otherwise withdraw a type that
        was deliberately brought back — the mirror image of the resurrection this tombstone
        exists to prevent.
        """
        from botocore.exceptions import ClientError
        from infra.repositories import EntityRepository

        mock_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
        )
        withdrew = EntityRepository().remove_entity_type(
            _TENANT, "sch-character", removed_at="2026-09-17T18:00:00Z"
        )
        assert withdrew is False
        assert "ConditionExpression" in mock_table.put_item.call_args.kwargs

    def test_a_removal_without_a_timestamp_still_withdraws_the_row(self, mock_table):
        """No stamp means no ordering fact to invent — the row is still withdrawn."""
        from infra.repositories import EntityRepository

        EntityRepository().remove_entity_type(_TENANT, "sch-character")

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["removed"] is True
        assert "source_updated_at" not in item


class TestListEntityTypes:
    def test_a_tombstone_is_never_listed(self, mock_table):
        """One exclusion on the only read of the prefix covers every reader."""
        from infra.repositories import EntityRepository

        mock_table.query.return_value = {
            "Items": [
                {"entity_type_id": "character"},
                {"entity_type_id": "retired", "removed": True},
            ]
        }

        result = EntityRepository().list_entity_types(_TENANT)

        assert [r["entity_type_id"] for r in result] == ["character"]

    def test_returns_items_from_single_page(self, mock_table):
        from infra.repositories import EntityRepository

        rows = [{"entity_type_id": "character"}, {"entity_type_id": "vehicle"}]
        mock_table.query.return_value = {"Items": rows}

        result = EntityRepository().list_entity_types(_TENANT)

        assert result == rows
        mock_table.query.assert_called_once()

    def test_follows_pagination_cursor(self, mock_table):
        from infra.repositories import EntityRepository

        mock_table.query.side_effect = [
            {"Items": [{"entity_type_id": "a"}], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [{"entity_type_id": "b"}]},
        ]

        result = EntityRepository().list_entity_types(_TENANT)

        assert [r["entity_type_id"] for r in result] == ["a", "b"]
        assert mock_table.query.call_count == 2
        # Second call resumes from the first page's LastEvaluatedKey.
        assert mock_table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "x",
            "SK": "y",
        }


class TestUpsertEntityTypeOrdering:
    """The monotonic guard: two event families feed one row, unordered.

    Without the conditional put, a redelivered stale `BlockVersionPublished`
    arriving after a newer `BlockPresentationUpdated` silently reverts the
    newer labels — a full-row replace is last-writer-wins, and EventBridge→SQS
    guarantees neither order nor exactly-once.
    """

    def test_a_timestamped_write_is_conditional(self, mock_table):
        from infra.repositories import EntityRepository

        wrote = EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-episode",
            slug="episode",
            display_name="Episode",
            source_updated_at="2026-09-08T01:00:00+00:00",
        )
        assert wrote is True
        kwargs = mock_table.put_item.call_args.kwargs
        # Stored in the normalised fixed-width form, so the condition below orders
        # chronologically — see `TestTheOrderingStampIsComparable`.
        assert kwargs["Item"]["source_updated_at"] == "2026-09-08T01:00:00.000000Z"
        assert "ConditionExpression" in kwargs

    def test_a_stale_write_is_a_reported_no_op(self, mock_table):
        from botocore.exceptions import ClientError
        from infra.repositories import EntityRepository

        mock_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
        )
        wrote = EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-episode",
            slug="episode",
            display_name="Episode",
            source_updated_at="2020-01-01T00:00:00+00:00",
        )
        assert wrote is False

    def test_any_other_client_error_still_raises(self, mock_table):
        from botocore.exceptions import ClientError
        from infra.repositories import EntityRepository

        mock_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem"
        )
        with pytest.raises(ClientError):
            EntityRepository().upsert_entity_type(
                _TENANT,
                "sch-episode",
                slug="episode",
                display_name="Episode",
                source_updated_at="2026-09-08T01:00:00+00:00",
            )

    def test_a_v1_write_carries_no_condition(self, mock_table):
        """The V1 path has a single producer — nothing to order against, and a
        condition keyed on an attribute V1 rows never wrote would refuse them."""
        from infra.repositories import EntityRepository

        wrote = EntityRepository().upsert_entity_type(
            _TENANT, "sch-person", slug="person", display_name="Person"
        )
        assert wrote is True
        kwargs = mock_table.put_item.call_args.kwargs
        assert "ConditionExpression" not in kwargs
        assert "source_updated_at" not in kwargs["Item"]


class TestCatalogRowHeadroom:
    """A maximal projected row stays small enough for the UNPAGED catalog read.

    ``GET /entities/types`` reads the whole partition and returns everything —
    no cursor. That is fine for a catalog of tens of types, but this codebase
    has already eaten one unpaged-read defect (``MAX_SYSTEM_CATALOG_SIZE``
    59→125 truncated the field picker on a dev environment), so growth gets a build-time
    pin: a row at every presentation bound must stay under 8KB, which keeps
    even an absurd 500-type catalog (~4MB) inside the 6MB Lambda response
    ceiling with room for the envelope.
    """

    def test_a_maximal_row_stays_under_the_headroom_threshold(self, mock_table):
        import json

        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-" + "0" * 36,
            slug="s" * 128,
            display_name="d" * 256,
            plural_display_name="p" * 256,
            icon="i" * 256,
            title_field="t" * 128,
            subtitle_field="u" * 128,
            thumbnail_field="k" * 128,
            color="c" * 256,
            list_columns=["l" * 128] * 32,
            source_updated_at="2026-09-08T00:00:00+00:00",
        )
        item = mock_table.put_item.call_args.kwargs["Item"]
        size = len(json.dumps(item).encode("utf-8"))
        assert size < 8 * 1024, (
            f"a maximal entity-type catalog row serializes to {size} bytes; the catalog "
            "read is UNPAGED, so row growth multiplies straight into the response. "
            "Tighten the presentation bounds or page GET /entities/types."
        )


class TestTheOrderingStampIsComparable:
    """The monotonic guard is a STRING comparison, so its format has to sort correctly.

    `utc_iso()` builds stamps with `datetime.isoformat()`, which omits `.ffffff` when
    `microsecond == 0`. Because `.` (0x2E) sorts before `Z` (0x5A), a whole-second stamp
    compares as LATER than a sub-second stamp in the same second — inverting the guard in
    both directions, including the one that silently refuses a newer projection as stale.
    """

    def test_a_whole_second_stamp_is_widened_to_compare_correctly(self) -> None:
        from infra.repositories import _sortable_stamp

        whole = _sortable_stamp("2026-09-17T18:37:04Z")
        sub = _sortable_stamp("2026-09-17T18:37:04.500000Z")
        assert whole == "2026-09-17T18:37:04.000000Z"
        assert whole < sub, "chronological order must survive a lexicographic comparison"

    def test_ordering_holds_across_the_second_boundary(self) -> None:
        from infra.repositories import _sortable_stamp

        stamps = [
            "2026-09-17T18:37:03.999999Z",
            "2026-09-17T18:37:04Z",
            "2026-09-17T18:37:04.000001Z",
            "2026-09-17T18:37:05Z",
        ]
        normalised = [_sortable_stamp(s) for s in stamps]
        assert normalised == sorted(normalised), normalised

    def test_an_offset_stamp_is_converted_to_utc(self) -> None:
        """A producer that sends +00:00 (or any offset) must not sort into a different era."""
        from infra.repositories import _sortable_stamp

        assert _sortable_stamp("2026-09-17T18:37:04.500000+00:00") == (
            "2026-09-17T18:37:04.500000Z"
        )
        assert _sortable_stamp("2026-09-17T20:37:04.500000+02:00") == (
            "2026-09-17T18:37:04.500000Z"
        )

    def test_a_malformed_stamp_is_passed_through_not_raised(self) -> None:
        """A projection worker must not die on a bad stamp, and must not STORE one."""
        from infra.repositories import _sortable_stamp

        assert _sortable_stamp("not-a-timestamp") is None
        assert _sortable_stamp("") is None

    def test_an_unorderable_stamp_is_never_stored_or_conditioned_on(self, mock_table) -> None:
        """The wedge this prevents, spelled out.

        A stored malformed stamp is compared against every later write by
        ``source_updated_at <= :incoming``, and ``"not-a-timestamp" > "2026-…"`` because
        ``n`` (0x6E) sorts after ``2`` (0x32). Persisting it would therefore refuse every
        subsequent legitimate projection for this row, permanently and silently. The row
        is still written — the presentation it carries would otherwise be lost — but with
        no stamp and no condition, so the next well-formed event orders normally through
        the ``not_exists()`` arm.
        """
        from infra.repositories import EntityRepository

        wrote = EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-episode",
            slug="episode",
            display_name="Episode",
            source_updated_at="not-a-timestamp",
        )
        assert wrote is True
        kwargs = mock_table.put_item.call_args.kwargs
        assert "source_updated_at" not in kwargs["Item"], (
            "an uncomparable value must not become the ordering key every later write "
            "is compared against"
        )
        assert "ConditionExpression" not in kwargs
        assert kwargs["Item"]["plural_display_name"], "the projection itself still landed"

    def test_the_stored_attribute_uses_the_normalised_form(self, mock_table) -> None:
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-episode",
            slug="episode",
            display_name="Episode",
            source_updated_at="2026-09-17T18:37:04Z",
        )
        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["source_updated_at"] == "2026-09-17T18:37:04.000000Z"


class TestTheDisplaySweepWatermarkSurvivesACatalogWrite:
    """The watermark lives on its OWN item, because the catalog's put replaces the row.

    Found on a real deployment, not here: the watermark started as an attribute of the
    ENTITYTYPE# row, and `upsert_entity_type` writes that row with a wholesale `put_item`
    — deliberately, so clearing a pointer in the source schema clears it here. One
    icon-only PATCH therefore projected the catalog row and silently deleted the watermark
    the read plane had just written, leaving the staleness guard reading "no watermark" and
    failing open. Ownership by convention is not enough when a co-tenant replaces the whole
    item, so the ownership is now physical.
    """

    def test_the_watermark_is_not_written_to_the_entity_type_row(self, mock_table) -> None:
        from infra.repositories import EntityRepository

        EntityRepository().advance_display_sweep_watermark(
            _TENANT, "sch-episode", "2026-09-17T18:37:04Z"
        )
        key = mock_table.update_item.call_args.kwargs["Key"]
        assert key["SK"] == "TYPEDISPLAY#sch-episode", (
            "on the ENTITYTYPE# row the catalog's put_item would delete it"
        )
        assert not key["SK"].startswith("ENTITYTYPE#")

    def test_a_catalog_projection_does_not_touch_the_watermark_item(self, mock_table) -> None:
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-episode",
            slug="episode",
            display_name="Episode",
            source_updated_at="2026-09-17T18:37:04Z",
        )
        written = mock_table.put_item.call_args.kwargs["Item"]
        assert written["SK"] == "ENTITYTYPE#sch-episode"
        assert "display_swept_at" not in written, (
            "the catalog worker neither carries nor clobbers the read plane's watermark"
        )

    def test_the_watermark_item_is_created_on_a_first_sweep(self, mock_table) -> None:
        """Its existence is this worker's business, not the catalog consumer's."""
        from infra.repositories import EntityRepository

        assert EntityRepository().advance_display_sweep_watermark(
            _TENANT, "sch-episode", "2026-09-17T18:37:04Z"
        )
        kwargs = mock_table.update_item.call_args.kwargs
        assert "ConditionExpression" in kwargs
        assert kwargs["ExpressionAttributeValues"][":stamp"] == "2026-09-17T18:37:04.000000Z"

    def test_a_tombstoned_type_is_still_excluded_from_listings(self, mock_table) -> None:
        """The new prefix must not leak into the ENTITYTYPE# listing."""
        from infra.repositories import EntityRepository

        mock_table.query.return_value = {
            "Items": [{"entity_type_id": "episode"}, {"entity_type_id": "gone", "removed": True}]
        }
        rows = EntityRepository().list_entity_types(_TENANT)
        assert [r["entity_type_id"] for r in rows] == ["episode"]


class TestLooseBlobSwitch:
    def test_the_switch_moves_on_a_live_row_ordered_on_the_block_seq(self, mock_table):
        from infra.repositories import EntityRepository

        assert EntityRepository().set_entity_type_loose_blob_index(
            _TENANT, "sch-person", enabled=True, seq=5
        )
        call = mock_table.update_item.call_args.kwargs
        assert call["Key"] == {"PK": f"TENANT#{_TENANT}", "SK": "ENTITYTYPE#sch-person"}
        assert call["ExpressionAttributeValues"] == {":on": True, ":seq": 5}
        assert "settings_seq <= :seq" in call["ConditionExpression"]
        assert "attribute_not_exists(removed)" in call["ConditionExpression"]

    def test_a_stale_or_absent_row_is_a_reported_no_op(self, mock_table):
        from botocore.exceptions import ClientError
        from infra.repositories import EntityRepository

        mock_table.update_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem"
        )
        assert not EntityRepository().set_entity_type_loose_blob_index(
            _TENANT, "sch-person", enabled=True, seq=5
        )

    def test_the_upsert_stores_the_closure_the_switch_and_the_seq(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_entity_type(
            _TENANT,
            "sch-person",
            slug="person",
            display_name="Person",
            open_version=True,
            loose_blob_index=True,
            settings_seq=4,
        )
        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["open"] is True and item["loose_blob_index"] is True
        assert item["settings_seq"] == 4
