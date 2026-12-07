"""Moment rows carry their owning asset's card facts (the Fields menu on moment cards)."""

from __future__ import annotations

from unittest.mock import patch

_ROUTE = "routes.content_search"

ASSET_DOC = {
    "document_kind": "asset",
    "asset_id": "a1",
    "title": "clip.mp4",
    "asset_type": "video",
    "created_at": "2026-10-23T00:00:00Z",
    "tags": ["news"],
    "provenance": {"big": "block"},
    "metadata": {"technical": {"general": {"fileSizeBytes": 10}}, "speech.diarization": {"x": 1}},
    "representations": [
        {
            "purposes": ["source/original"],
            "size_bytes": 99,
            "components": [{"huge": True}],
            "technical": {"fileSizeBytes": 99, "codec": "H264"},
        },
        {
            "purposes": ["proxy/viewing"],
            "technical": {"resolution": {"width": 1920, "height": 1080}},
        },
    ],
}


def _segment(aid="a1"):
    return {"document_kind": "segment", "asset_id": aid, "doc_id": f"s-{aid}", "label": "words"}


def test_reuses_an_asset_row_on_the_page_without_a_fetch():
    from routes.content_search import _attach_owning_assets

    with patch(f"{_ROUTE}.search_gateway") as gateway:
        out = _attach_owning_assets([ASSET_DOC, _segment()], tenant_id="tnt_0000000000000001")
    gateway.fetch_documents.assert_not_called()
    facts = out[1]["owning_asset"]
    assert facts["created_at"] == "2026-10-23T00:00:00Z" and facts["tags"] == ["news"]
    # Compact: only the technical metadata and the card's representation facts ride along.
    assert facts["metadata"] == {"technical": {"general": {"fileSizeBytes": 10}}}
    assert facts["representations"][0] == {
        "purposes": ["source/original"],
        "size_bytes": 99,
        "technical": {"fileSizeBytes": 99},
    }
    assert "provenance" not in facts
    assert "owning_asset" not in out[0]


def test_fetches_missing_assets_in_one_call():
    from routes.content_search import _attach_owning_assets

    with patch(f"{_ROUTE}.search_gateway") as gateway:
        gateway.fetch_documents.return_value = {"tnt_0000000000000001:a1": ASSET_DOC}
        out = _attach_owning_assets(
            [_segment(), _segment(), _segment("gone")], tenant_id="tnt_0000000000000001"
        )
    (refs,), _ = gateway.fetch_documents.call_args
    assert [doc_id for _, doc_id in refs] == [
        "tnt_0000000000000001:a1",
        "tnt_0000000000000001:gone",
    ]
    assert out[0]["owning_asset"]["title"] == "clip.mp4"
    assert "owning_asset" not in out[2]


def test_a_failed_fetch_leaves_the_page_as_it_was():
    from routes.content_search import _attach_owning_assets

    rows = [_segment()]
    with patch(f"{_ROUTE}.search_gateway") as gateway:
        gateway.fetch_documents.side_effect = RuntimeError("down")
        assert _attach_owning_assets(rows, tenant_id="tnt_0000000000000001") == rows


def test_a_page_without_moments_is_untouched():
    from routes.content_search import _attach_owning_assets

    with patch(f"{_ROUTE}.search_gateway") as gateway:
        assert _attach_owning_assets([ASSET_DOC], tenant_id="tnt_0000000000000001") == [ASSET_DOC]
    gateway.fetch_documents.assert_not_called()
