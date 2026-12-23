"""``indexing`` and ``loose_blob_index`` on the block config route (SCHEMA-077 to SCHEMA-080).

Settings are changed in place on the config row, checked against the block's live version.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from domain.records import (
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    IndexFlags,
)
from domain.vocabulary import VersionStatus

import tests.schema.api.test_blocks_routes as base

_BLOCK = base._BLOCK
_event = base._event
_resolve = base._resolve


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    ctx.has_permission.return_value = True
    with patch("api.routes.blocks.get_current_context", return_value=ctx):
        yield ctx


def _field(field_id: str, type_: str, **floor: Any) -> Field:
    return Field(
        field_id=field_id,
        type=type_,
        owner_tenant_id="t-acme",
        capability_floor=Capability(**floor),
    )


def _live(*, open_: bool = True) -> BlockVersion:
    fields = [
        _field("f-title", "string", searchable=False),
        _field("f-count", "integer", searchable=False),
        _field("f-blob", "openMap", searchable=False),
        _field("f-on", "string", searchable=True, filterable=True),
        _field("f-geo", "geoPoint", searchable=False),
    ]
    names = {"f-title": "title", "f-count": "count", "f-blob": "blob", "f-on": "on", "f-geo": "geo"}
    return BlockVersion(
        block_id=_BLOCK,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id=f.field_id, name=names[f.field_id]) for f in fields],
        field_snapshot=fields,
        open=open_,
    )


def _patch(
    body: dict[str, Any],
    *,
    config: BlockConfig | None = None,
    live=None,
    events: list[Any] | None = None,
):
    config = config or BlockConfig()
    events = events if events is not None else []
    live = _live() if live is None else live
    stored: list[BlockConfig] = []
    from api.routes.blocks import _serialize_config
    from preconditions import compute_etag

    with (
        patch("api.routes.blocks._repository.get_block", return_value=base._block()),
        patch("api.routes.blocks._repository.get_block_config", return_value=config),
        patch("api.routes.blocks._repository.list_block_versions", return_value=[live]),
        patch("api.routes.blocks.record_event", side_effect=lambda e: events.append(e) or e),
        patch("api.routes.blocks.publish_recorded"),
        patch(
            "api.routes.blocks._repository.put_block_config",
            side_effect=lambda t, i, c, **_k: stored.append(c) or c,
        ),
        patch(
            "api.routes.blocks._repository.put_block_config_and_bump_publish_seq",
            side_effect=lambda t, b, c, **_k: stored.append(c) or (c, b.publish_seq + 1),
        ),
    ):
        status, resp, _ = _resolve(
            _event(
                "PATCH",
                f"/schemas/blocks/{_BLOCK}/config",
                body,
                headers={"If-Match": compute_etag(_serialize_config(config))},
            )
        )
    return status, resp, stored


class TestIndexingTurnOn:
    def test_a_flag_turns_on_in_place_and_reads_back(self, context):
        status, resp, stored = _patch({"indexing": {"title": {"searchable": True}}})
        assert status == 200, resp
        assert stored[0].indexing["title"].searchable is True
        assert resp["data"]["indexing"]["title"] == {
            "searchable": True,
            "filterable": False,
            "sortable": False,
        }

    def test_filter_and_sort_turn_on_for_a_typed_field(self, context):
        status, _, stored = _patch({"indexing": {"count": {"filterable": True, "sortable": True}}})
        assert status == 200
        assert stored[0].indexing["count"] == IndexFlags(filterable=True, sortable=True)

    def test_a_patch_keeps_other_fields_and_flags(self, context):
        config = BlockConfig(indexing={"title": IndexFlags(searchable=True)})
        status, _, stored = _patch({"indexing": {"count": {"filterable": True}}}, config=config)
        assert status == 200
        assert set(stored[0].indexing) == {"title", "count"}

    def test_restating_a_flag_that_is_on_is_a_no_op(self, context):
        config = BlockConfig(indexing={"title": IndexFlags(searchable=True)})
        status, _, stored = _patch({"indexing": {"title": {"searchable": True}}}, config=config)
        assert status == 200 and stored[0].indexing["title"].searchable

    def test_a_flag_the_floor_already_turns_on_may_be_restated(self, context):
        status, _, _ = _patch({"indexing": {"on": {"filterable": True}}})
        assert status == 200


class TestIndexingRefusals:
    def test_a_name_the_live_version_lacks_is_refused(self, context):
        status, resp, stored = _patch({"indexing": {"nope": {"searchable": True}}})
        assert status == 422 and not stored
        assert "SCHEMA-077" in str(resp)

    def test_a_block_with_no_live_version_names_no_field(self, context):
        status, resp, _ = _patch(
            {"indexing": {"title": {"searchable": True}}},
            live=_live().model_copy(update={"status": VersionStatus.ARCHIVED}),
        )
        assert status == 422 and "SCHEMA-077" in str(resp)

    @pytest.mark.parametrize(
        ("name", "flag"),
        [
            ("count", "searchable"),  # a number is not free text
            ("blob", "filterable"),  # flat rung: word search only
            ("blob", "sortable"),
            ("geo", "searchable"),
        ],
    )
    def test_a_capability_the_type_or_level_does_not_allow_is_refused(self, context, name, flag):
        status, resp, stored = _patch({"indexing": {name: {flag: True}}})
        assert status == 422 and not stored
        assert "SCHEMA-078" in str(resp)

    def test_the_flat_level_allows_word_search(self, context):
        status, _, _ = _patch({"indexing": {"blob": {"searchable": True}}})
        assert status == 200

    def test_turning_a_stored_flag_off_is_refused(self, context):
        config = BlockConfig(indexing={"title": IndexFlags(searchable=True)})
        status, resp, stored = _patch({"indexing": {"title": {"searchable": False}}}, config=config)
        assert status == 422 and not stored
        assert "SCHEMA-079" in str(resp)

    def test_turning_a_floor_flag_off_is_refused(self, context):
        status, resp, _ = _patch({"indexing": {"on": {"filterable": False}}})
        assert status == 422 and "SCHEMA-079" in str(resp)

    def test_turning_off_a_flag_that_is_off_is_a_no_op(self, context):
        status, _, _ = _patch({"indexing": {"title": {"sortable": False}}})
        assert status == 200

    def test_an_unknown_flag_or_a_non_boolean_is_422(self, context):
        assert _patch({"indexing": {"title": {"facetable": True}}})[0] == 422
        assert _patch({"indexing": {"title": {"searchable": "yes"}}})[0] == 422


class TestLooseBlobSwitch:
    def test_it_is_off_by_default(self, context):
        assert BlockConfig().loose_blob_index is False

    def test_it_turns_on_for_an_open_block(self, context):
        status, resp, stored = _patch({"looseBlobIndex": True})
        assert status == 200 and resp["data"]["looseBlobIndex"] is True
        assert stored[0].loose_blob_index is True

    def test_on_a_closed_block_it_is_refused_not_ignored(self, context):
        status, resp, stored = _patch({"looseBlobIndex": True}, live=_live(open_=False))
        assert status == 422 and not stored
        assert "SCHEMA-080" in str(resp)

    def test_turning_it_off_is_always_allowed(self, context):
        config = BlockConfig(loose_blob_index=True)
        status, _, stored = _patch(
            {"looseBlobIndex": False}, config=config, live=_live(open_=False)
        )
        assert status == 200 and stored[0].loose_blob_index is False


class TestBlockSettingsUpdated:
    def _events(self, body, **kwargs):
        events: list[Any] = []
        status, resp, _ = _patch(body, events=events, **kwargs)
        assert status == 200, resp
        return events

    def test_a_flag_turn_on_announces_the_new_publish_seq(self, context):
        [event] = self._events({"indexing": {"title": {"searchable": True}}})
        assert event.detail_type == "BlockSettingsUpdated"
        assert event.changed == ["indexing"]
        assert event.publish_seq == base._block().publish_seq + 1
        assert (event.block_id, event.namespace, event.scope, event.tenant_id) == (
            _BLOCK,
            "acme.editorial",
            "asset",
            "t-acme",
        )

    def test_the_loose_blob_switch_announces(self, context):
        [event] = self._events({"looseBlobIndex": True})
        assert event.changed == ["loose_blob_index"]

    def test_applies_to_announces(self, context):
        [event] = self._events({"appliesTo": ["video"]})
        assert event.changed == ["applies_to"]

    def test_several_changes_are_named_together(self, context):
        [event] = self._events({"appliesTo": ["video"], "looseBlobIndex": True})
        assert event.changed == ["loose_blob_index", "applies_to"]

    def test_a_change_with_no_index_effect_announces_nothing(self, context):
        assert self._events({"aliasPolicy": "latest"}) == []

    def test_restating_a_setting_announces_nothing(self, context):
        config = BlockConfig(indexing={"title": IndexFlags(searchable=True)}, applies_to=["video"])
        events = self._events(
            {"indexing": {"title": {"searchable": True}}, "appliesTo": ["video"]}, config=config
        )
        assert events == []

    def test_a_refused_change_announces_nothing(self, context):
        events: list[Any] = []
        status, _, _ = _patch({"indexing": {"nope": {"searchable": True}}}, events=events)
        assert status == 422 and events == []


def test_block_import_is_used() -> None:
    assert Block
