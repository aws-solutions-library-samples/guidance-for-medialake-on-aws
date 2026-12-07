"""The index worker's document must match the OpenSearch mapping.

``COLLECTIONS_TEMPLATE_BODY`` is ``dynamic: False``, so any field the worker
emits that the mapping does not declare is **silently dropped** — the document
indexes "successfully" and the field is simply not queryable. That failure is
invisible in both the worker's tests and the infra tests, because neither side
knows about the other. This test is the seam.
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib  # noqa: F401  (kept for parity with other infra-adjacent tests)
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKER = (
    _REPO_ROOT / "backend" / "src" / "collections" / "workers" / "index_collections" / "handler.py"
)


def _load_worker() -> ModuleType:
    """Load the index worker without importing the whole backend package tree."""
    fake_opensearch = MagicMock()
    fake_opensearch.get_client = lambda *a, **k: MagicMock()
    sys.modules.setdefault("opensearch_client", fake_opensearch)

    spec = importlib.util.spec_from_file_location("_collections_indexer", _WORKER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["_collections_indexer"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def worker() -> ModuleType:
    return _load_worker()


@pytest.fixture(scope="module")
def mapped_fields() -> set[str]:
    from constants import OpenSearch as OsConst

    return set(OsConst.COLLECTIONS_TEMPLATE_BODY["template"]["mappings"]["properties"])


def _full_core_row() -> dict:
    """A DynamoDB NewImage carrying every field the service can persist."""
    return {
        "tenant_id": {"S": "t-1"},
        "collection_id": {"S": "c-1"},
        "name": {"S": "Q4 Campaign"},
        "description": {"S": "desc"},
        "collection_type_id": {"S": "campaign"},
        "owner_id": {"S": "u-1"},
        "owner_team_id": {"NULL": True},
        "parent_collection_id": {"S": "p-1"},
        "ancestor_ids": {"L": [{"S": "root"}, {"S": "p-1"}]},
        "cover_image_asset_id": {"S": "a-cover"},
        "color": {"S": "#fff"},
        "membership_type": {"S": "hybrid"},
        "asset_count": {"N": "12"},
        "sub_collection_count": {"N": "3"},
        "schema_id": {"S": "campaign-v1"},
        "metadata": {"M": {"budget": {"N": "500"}}},
        "tags": {"L": [{"S": "q4"}]},
        "status": {"S": "active"},
        "created_at": {"S": "2026-01-01T00:00:00Z"},
        "created_by": {"S": "u-1"},
        "updated_at": {"S": "2026-01-02T00:00:00Z"},
        "updated_by": {"S": "u-1"},
        "version": {"N": "2"},
        "shared_with_users": {"M": {"u-2": {"M": {"permission": {"S": "editor"}}}}},
        "shared_with_teams": {"M": {"tm-1": {"M": {"permission": {"S": "viewer"}}}}},
        "creation_context": {
            "M": {
                "source": {"S": "pipeline"},
                "pipeline_id": {"S": "p"},
                "execution_id": {"S": "e"},
                "node_id": {"S": "n"},
            }
        },
    }


class TestIndexerMatchesMapping:
    def test_every_emitted_field_is_mapped(self, worker, mapped_fields):
        """A field the mapping does not declare is silently dropped at index time."""
        document = worker._document(_full_core_row())
        unmapped = sorted(set(document) - mapped_fields)
        assert not unmapped, (
            "the index worker emits fields the collections mapping does not "
            f"declare, so they will be silently dropped: {unmapped}"
        )

    def test_acl_maps_are_never_emitted(self, worker):
        """The raw sharing maps are the ACL — they must not reach the index."""
        document = worker._document(_full_core_row())
        assert "shared_with_users" not in document
        assert "shared_with_teams" not in document

    def test_shared_with_is_flattened_for_querying(self, worker):
        document = worker._document(_full_core_row())
        shared = {
            (entry["principalType"], entry["principalId"], entry["permission"])
            for entry in document["sharedWith"]
        }
        assert shared == {("user", "u-2", "editor"), ("team", "tm-1", "viewer")}

    def test_document_id_is_tenant_scoped(self, worker):
        assert worker._document_id(_full_core_row()) == "t-1#c-1"

    def test_numeric_fields_are_plain_numbers(self, worker):
        """DynamoDB numbers arrive as strings; the index needs real numbers."""
        document = worker._document(_full_core_row())
        assert document["asset_count"] == 12
        assert document["sub_collection_count"] == 3
        assert isinstance(document["asset_count"], int)

    def test_nested_metadata_is_converted(self, worker):
        document = worker._document(_full_core_row())
        assert document["metadata"] == {"budget": 500}

    def test_creation_context_is_converted(self, worker):
        document = worker._document(_full_core_row())
        assert document["creation_context"]["source"] == "pipeline"
        assert document["creation_context"]["pipeline_id"] == "p"
