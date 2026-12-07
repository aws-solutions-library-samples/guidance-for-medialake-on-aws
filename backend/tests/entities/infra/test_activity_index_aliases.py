"""The Activity index is read through a read alias and written through a write alias.

The stack defines neither yet, so both fall back to the concrete index; the day it does,
no code changes. These tests pin which operation uses which name.
"""

from __future__ import annotations

import importlib.util
from unittest.mock import MagicMock

import pytest


@pytest.fixture()
def module(monkeypatch):
    def load(**env):
        for name in (
            "ACTIVITY_INDEX_NAME",
            "ACTIVITY_INDEX_READ_ALIAS",
            "ACTIVITY_INDEX_WRITE_ALIAS",
        ):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        from infra import activity_index

        # Loaded under another name so the real module, and the error class the routes
        # caught at import time, stay untouched for every other test.
        spec = importlib.util.spec_from_file_location(
            "_activity_index_probe", activity_index.__file__
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        client = MagicMock()
        client.bulk.return_value = {"items": [{"index": {"status": 201}}]}
        client.delete_by_query.return_value = {"deleted": 2}
        client.count.return_value = {"count": 5}
        client.search.return_value = {"hits": {"hits": [], "total": {"value": 0}}}
        monkeypatch.setattr(module, "_client", lambda: client)
        return module, client

    return load


ROW = {
    "tenant_id": "t",
    "entity_id": "e",
    "activity_id": "op#e",
    "operation_id": "op",
    "kind": "entity.updated",
    "role": "primary",
    "occurred_at": "2026-11-17T00:00:00.000000Z",
    "actor": {"type": "user", "id": "u"},
}


def test_without_aliases_everything_uses_the_concrete_index(module):
    activity, client = module()
    activity.index_documents([ROW])
    activity.delete_entity_documents("t", "e")
    activity.count_entity_documents("t", "e")
    activity.search_activity("t", "e", filters=[], size=5, search_after=None)
    assert activity.READ_INDEX == activity.WRITE_INDEX == "entity-activity-0001"
    assert client.delete_by_query.call_args.kwargs["index"] == "entity-activity-0001"
    assert client.count.call_args.kwargs["index"] == "entity-activity-0001"
    assert client.search.call_args.kwargs["index"] == "entity-activity-0001"


def test_with_aliases_reads_use_the_read_alias_and_writes_the_write_alias(module):
    activity, client = module(
        ACTIVITY_INDEX_NAME="entity-activity-0001",
        ACTIVITY_INDEX_READ_ALIAS="entity-activity-read",
        ACTIVITY_INDEX_WRITE_ALIAS="entity-activity-write",
    )
    activity.index_documents([ROW])
    activity.delete_entity_documents("t", "e")
    activity.count_entity_documents("t", "e")
    activity.search_activity("t", "e", filters=[], size=5, search_after=None)
    bulk = client.bulk.call_args.kwargs["body"].splitlines()[0]
    assert '"_index": "entity-activity-write"' in bulk
    assert client.delete_by_query.call_args.kwargs["index"] == "entity-activity-write"
    assert client.count.call_args.kwargs["index"] == "entity-activity-read"
    assert client.search.call_args.kwargs["index"] == "entity-activity-read"


def test_one_alias_set_leaves_the_other_on_the_concrete_index(module):
    activity, _client = module(ACTIVITY_INDEX_READ_ALIAS="entity-activity-read")
    assert activity.READ_INDEX == "entity-activity-read"
    assert activity.WRITE_INDEX == "entity-activity-0001"


def test_an_empty_alias_variable_is_ignored(module):
    activity, _client = module(ACTIVITY_INDEX_READ_ALIAS="", ACTIVITY_INDEX_WRITE_ALIAS="")
    assert activity.READ_INDEX == activity.WRITE_INDEX == "entity-activity-0001"
