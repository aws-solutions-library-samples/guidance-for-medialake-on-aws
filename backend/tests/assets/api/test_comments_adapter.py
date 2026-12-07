"""Tests for the asset SubjectAdapter."""

from unittest.mock import MagicMock

import pytest
from api.comments_adapter import AssetSubjectAdapter

from shared_utilities.refs import parse_ref

ASSET = parse_ref({"kind": "asset", "assetId": "ast-1"})
SEGMENT = parse_ref(
    {
        "kind": "asset_segment",
        "assetId": "ast-1",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 12500, "rate": 1000},
                "duration": {"value": 5750, "rate": 1000},
            },
        },
    }
)


def _ctx():
    return MagicMock(tenant_id="tenant-1", user_id="user-1")


def test_partition_key_is_the_owning_asset_partition():
    adapter = AssetSubjectAdapter(repository=MagicMock())
    assert adapter.partition_key("tenant-1", "ast-1") == "TENANT#tenant-1#ASSET#ast-1"


def test_serves_assets_and_asset_segments():
    adapter = AssetSubjectAdapter(repository=MagicMock())
    assert adapter.subject_kinds == ("asset", "asset_segment")
    assert adapter.owner_id(ASSET) == "ast-1"
    assert adapter.owner_id(SEGMENT) == "ast-1", "a segment's comments live with its asset"


def test_an_entity_has_no_owning_asset():
    adapter = AssetSubjectAdapter(repository=MagicMock())
    with pytest.raises(ValueError):
        adapter.owner_id(parse_ref({"kind": "entity", "entityId": "e"}))


def test_can_read_true_when_the_owning_asset_exists():
    repo = MagicMock()
    repo.find_meta_core.return_value = {"asset_id": "ast-1"}
    adapter = AssetSubjectAdapter(repository=repo)
    assert adapter.can_read(_ctx(), ASSET) is True
    assert adapter.can_read(_ctx(), SEGMENT) is True, "an extent adds no access of its own"
    repo.find_meta_core.assert_called_with("tenant-1", "ast-1")


def test_can_read_false_when_asset_missing():
    repo = MagicMock()
    repo.find_meta_core.return_value = None
    adapter = AssetSubjectAdapter(repository=repo)
    assert adapter.can_read(_ctx(), parse_ref({"kind": "asset", "assetId": "ast-missing"})) is False


def test_deep_link_targets_comments_tab_and_the_segment_extent():
    adapter = AssetSubjectAdapter(repository=MagicMock())
    assert adapter.deep_link(ASSET, "cmt_9") == "/assets/ast-1?comment=cmt_9"
    assert adapter.deep_link(SEGMENT, "cmt_9") == "/assets/ast-1?seg=t:12.5-18.25&comment=cmt_9"
