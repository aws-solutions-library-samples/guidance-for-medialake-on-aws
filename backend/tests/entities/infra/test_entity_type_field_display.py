"""The display list lands on the entity type catalog row, in order, only when set."""

import json

from .test_entity_type_repository import _TENANT, mock_table

__all__ = ["mock_table"]


def _upsert(**kwargs):
    from infra.repositories import EntityRepository

    EntityRepository().upsert_entity_type(
        _TENANT, "sch-" + "0" * 36, slug="episode", display_name="Episode", **kwargs
    )


def test_the_list_is_written_in_the_given_order_with_its_states(mock_table):
    _upsert(
        field_display=[
            {"name": "name", "show": "card"},
            {"name": "zeta", "show": "more"},
            {"name": "alpha", "show": "hidden"},
        ],
        unnamed_keys="hidden",
    )
    item = mock_table.put_item.call_args.kwargs["Item"]
    assert item["field_display"] == [
        {"name": "name", "show": "card"},
        {"name": "zeta", "show": "more"},
        {"name": "alpha", "show": "hidden"},
    ]
    assert item["unnamed_keys"] == "hidden"


def test_an_empty_list_and_the_default_are_stored_as_absent(mock_table):
    _upsert(field_display=None)
    item = mock_table.put_item.call_args.kwargs["Item"]
    assert "field_display" not in item
    assert "unnamed_keys" not in item


def test_a_full_list_stays_far_under_the_item_limit(mock_table):
    """The bound is 256 entries of 128-character names, inside a 32 KB presentation."""
    _upsert(
        field_display=[{"name": f"{'c' * 120}{i:04d}", "show": "more"} for i in range(256)],
    )
    item = mock_table.put_item.call_args.kwargs["Item"]
    assert len(json.dumps(item).encode("utf-8")) < 60 * 1024
