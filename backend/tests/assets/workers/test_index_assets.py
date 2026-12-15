"""Tests for the asset index worker (four-axis event routing)."""

from unittest.mock import patch

import pytest

_CORE_ROWS = [
    {
        "entity_type": "asset_core",
        "asset_id": "a1",
        "tenant_id": "t1",
        "title": "Clip",
        "asset_type": "video",
        "status": "active",
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "META#CORE",
    },
    {
        "entity_type": "representation",
        "representation_id": "rep-1",
        "purposes": ["source"],
        "structure": "single_file",
    },
]


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_asset_created_full_reindex(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS

    logic.process_event("evt-1", "t1", "AssetCreated", {"asset_id": "a1"})

    mock_repo.get_asset_tree.assert_called_once_with("t1", "a1")
    mock_gateway.index_asset.assert_called_once()
    doc = mock_gateway.index_asset.call_args.args[0]
    assert doc["asset_id"] == "a1"
    # DynamoDB structural keys are stripped from the indexed document.
    assert "PK" not in doc
    assert doc["representations"][0]["representation_id"] == "rep-1"


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_representation_superseded_triggers_reindex(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS
    logic.process_event("evt-2", "t1", "RepresentationSuperseded", {"asset_id": "a1"})
    mock_gateway.index_asset.assert_called_once()


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_segment_grain_metadata_events_do_nothing(mock_repo, mock_gateway):
    """A lane write lands every minute on a live source and cannot change the asset
    document (R6; task 0.6). Asset-whole metadata events still re-index."""
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS
    for detail_type in ("AssetMetadataUpdated", "MetadataAliasUpdated"):
        logic.process_event(
            "evt-s", "t1", detail_type, {"asset_id": "a1", "grain": "segment", "scope": "asset"}
        )
    mock_repo.get_asset_tree.assert_not_called()
    mock_gateway.index_asset.assert_not_called()

    logic.process_event(
        "evt-w",
        "t1",
        "AssetMetadataUpdated",
        {"asset_id": "a1", "grain": "asset", "scope": "asset"},
    )
    mock_gateway.index_asset.assert_called_once()


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_permanently_deleted_removes_document(mock_repo, mock_gateway):
    from workers.index_assets import logic

    logic.process_event("evt-3", "t1", "AssetPermanentlyDeleted", {"asset_id": "a1"})
    mock_gateway.delete_asset.assert_called_once_with("t1", "a1")
    mock_repo.get_asset_tree.assert_not_called()


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_moved_to_trash_rebuilds_from_the_core(mock_repo, mock_gateway):
    """A lifecycle event re-reads the asset instead of writing a partial status, so a
    late partial write can never put a trashed asset back to active."""
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = []
    logic.process_event("evt-4", "t1", "AssetMovedToTrash", {"asset_id": "a1"})
    mock_gateway.update_asset_fields.assert_not_called()
    mock_repo.get_asset_tree.assert_called_once_with("t1", "a1")


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_missing_asset_id_raises(mock_repo, mock_gateway):
    import pytest
    from workers.index_assets import logic

    with pytest.raises(ValueError):
        logic.process_event("evt-5", "t1", "AssetCreated", {})


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_tree_not_found_skips_index(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = []
    logic.process_event("evt-6", "t1", "AssetCreated", {"asset_id": "ghost"})
    mock_gateway.index_asset.assert_not_called()


# ---------------------------------------------------------------------------
# Asset↔asset edge events name `source_asset_id` / `target_asset_id`, not `asset_id`.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("detail_type", ["AssetRelationshipAdded", "AssetRelationshipRemoved"])
@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_asset_relationship_event_reindexes_both_endpoints(mock_repo, mock_gateway, detail_type):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS
    mock_repo.find_relationships_to.return_value = []
    mock_repo.list_meta_aliases.return_value = []

    logic.process_event(
        "evt-7",
        "t1",
        detail_type,
        {
            "source_asset_id": "derived",
            "target_asset_id": "origin",
            "tenant_id": "t1",
            "type": "DERIVED_FROM",
            "relationship_id": "rel-1",
        },
    )

    assert [c.args for c in mock_repo.get_asset_tree.call_args_list] == [
        ("t1", "derived"),
        ("t1", "origin"),
    ]
    assert mock_gateway.index_asset.call_count == 2


@pytest.mark.parametrize("detail_type", ["AssetRelationshipAdded", "AssetRelationshipRemoved"])
@pytest.mark.parametrize(
    "detail",
    [
        {"source_asset_id": "derived"},
        {"target_asset_id": "origin"},
        {"source_asset_id": "", "target_asset_id": "origin"},
        {"asset_id": "a1"},
    ],
)
@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_malformed_asset_relationship_event_raises(mock_repo, mock_gateway, detail, detail_type):
    from workers.index_assets import logic

    with pytest.raises(ValueError, match="source_asset_id or target_asset_id"):
        logic.process_event("evt-8", "t1", detail_type, detail)
    mock_repo.get_asset_tree.assert_not_called()
    mock_gateway.index_asset.assert_not_called()


# ---------------------------------------------------------------------------
# Denormalised search facets: type (asset_type) + sub-type (format) +
# representation purposes + thumbnail path.
# ---------------------------------------------------------------------------

_RICH_ROWS = [
    {
        "entity_type": "asset_core",
        "asset_id": "a1",
        "tenant_id": "t1",
        "title": "Clip",
        "asset_type": "video",
        "status": "active",
        "metadata": {"descriptive.base": {"tags": ["x"], "description": "Sunset reel"}},
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "META#CORE",
    },
    {
        "entity_type": "representation",
        "representation_id": "rep-src",
        "purposes": ["source/original"],
        # Tier 1 anchors on creation provenance, so the fixture has to
        # carry the marker `register_new_asset` stamps at intake. Without it this
        # rep is indistinguishable from a pipeline-produced one, and the asset
        # correctly reports no source-original format.
        "produced_by": {"kind": "connector_run"},
        "structure": "single_file",
    },
    {
        "entity_type": "component",
        "representation_id": "rep-src",
        "component_id": "comp-1",
        "format": "mp4",
    },
    {
        "entity_type": "representation",
        "representation_id": "rep-thumb",
        "purposes": ["still/thumbnail"],
        "structure": "single_file",
    },
    {
        "entity_type": "component",
        "representation_id": "rep-thumb",
        "component_id": "comp-2",
        "format": "jpg",
    },
    {
        "entity_type": "location",
        "representation_id": "rep-thumb",
        "component_id": "comp-2",
        "location_id": "loc-1",
        "uri": "s3://derived/tenant/t1/assets/a1/representations/rep-thumb/v1/thumbnail.jpg",
        "origin": "managed",
    },
]


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_index_doc_denormalizes_type_subtype_purposes_thumbnail(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _RICH_ROWS
    logic.process_event("evt", "t1", "AssetCreated", {"asset_id": "a1"})

    doc = mock_gateway.index_asset.call_args.args[0]
    # type = asset_type (media type); sub-type = format, from the CONNECTOR-INTAKE
    # rep — not from whichever rep currently holds the
    # `source_original` purpose, which is mutable.
    assert doc["asset_type"] == "video"
    assert doc["format"] == "mp4"
    # thumbnail derived from the managed thumbnail-purpose Location
    assert (
        doc["thumbnail_path"]
        == "/media/thumb/tenant/t1/assets/a1/representations/rep-thumb/v1/thumbnail.jpg"
    )
    # union of all representation purposes
    assert sorted(doc["purposes"]) == ["source/original", "still/thumbnail"]
    # descriptive.base is denormalized to the top level the profile binds to, and the
    # never-versioned (minted) value is projected under metadata too.
    assert doc["tags"] == ["x"]
    assert doc["description"] == "Sunset reel"
    assert doc["metadata"]["descriptive.base"] == {"tags": ["x"], "description": "Sunset reel"}


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_index_doc_handles_missing_format_and_thumbnail(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = [
        {
            "entity_type": "asset_core",
            "asset_id": "a2",
            "tenant_id": "t1",
            "title": "Doc",
            "asset_type": "document",
            "status": "active",
            "PK": "TENANT#t1#ASSET#a2",
            "SK": "META#CORE",
        },
        {
            "entity_type": "representation",
            "representation_id": "rep-src",
            "purposes": ["source/original"],
            "structure": "single_file",
        },
    ]
    logic.process_event("evt", "t1", "AssetCreated", {"asset_id": "a2"})

    doc = mock_gateway.index_asset.call_args.args[0]
    assert doc["format"] is None
    assert doc["thumbnail_path"] is None
    assert doc["purposes"] == ["source/original"]


class TestExtractThumbnailPath:
    """The grid thumbnail must be a single displayable still, never a filmstrip.

    Regression for the "random broken thumbnail" 403: ``still/filmstrip`` is a
    ``still/*`` purpose whose managed Location is a frame-sequence PREFIX
    (``.../v1/``), not an object. The indexer used to match the ``still/`` type
    prefix and could pick it, yielding a ``/media/thumb/.../v1/`` path the media
    plane answers with 403. It now matches ``still/thumbnail``/``still/poster``
    exactly, mirroring ``domain.summary_media``.
    """

    @staticmethod
    def _rep(purpose: str, uri: str, origin: str = "managed") -> dict:
        return {
            "purposes": [purpose],
            "components": [{"locations": [{"uri": uri, "origin": origin}]}],
        }

    def test_prefers_thumbnail_over_filmstrip(self):
        from workers.index_assets import logic

        reps = [
            # filmstrip FIRST — a bare prefix Location, must not be chosen
            self._rep("still/filmstrip", "s3://d/tenant/t1/assets/a1/representations/rep-f/v1/"),
            self._rep(
                "still/thumbnail", "s3://d/tenant/t1/assets/a1/representations/rep-t/v1/poster.jpg"
            ),
        ]
        assert (
            logic._extract_thumbnail_path(reps)
            == "/media/thumb/tenant/t1/assets/a1/representations/rep-t/v1/poster.jpg"
        )

    def test_poster_is_used_when_no_thumbnail(self):
        from workers.index_assets import logic

        reps = [
            self._rep("still/filmstrip", "s3://d/tenant/t1/assets/a1/representations/rep-f/v1/"),
            self._rep(
                "still/poster", "s3://d/tenant/t1/assets/a1/representations/rep-p/v1/poster.jpg"
            ),
        ]
        assert (
            logic._extract_thumbnail_path(reps)
            == "/media/thumb/tenant/t1/assets/a1/representations/rep-p/v1/poster.jpg"
        )

    def test_skips_a_prefix_location_even_under_an_accepted_purpose(self):
        from workers.index_assets import logic

        # Defensive: a thumbnail-purpose rep whose Location is somehow a prefix
        # must not produce a prefix path.
        reps = [
            self._rep("still/thumbnail", "s3://d/tenant/t1/assets/a1/representations/rep-t/v1/")
        ]
        assert logic._extract_thumbnail_path(reps) is None


class TestExtractionHelpers:
    """Direct unit tests for the pure denormalisation helpers."""

    def test_extract_format_reads_the_connector_intake_representation(self):
        """The anchor is creation provenance, not purpose."""
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["proxy/viewing"],
                "produced_by": {"kind": "node_run"},
                "components": [{"format": "webm"}],
            },
            {
                "purposes": ["source/original"],
                "produced_by": {"kind": "connector_run"},
                "components": [{"format": "mov"}],
            },
        ]
        assert logic._extract_format(reps) == "mov"

    def test_a_promoted_purpose_does_not_move_the_anchor(self):
        """Purposes are MUTABLE — there is a RepresentationPurposesChanged event.

        Anchoring on `source_original` meant the asset's format silently started
        coming from a different representation the first time anyone promoted a
        rep. Here the intake rep has been promoted past `source_original` and must
        still be the one Tier 1 reads.
        """
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["source/original"],
                "produced_by": {"kind": "node_run"},
                "components": [{"format": "webm"}],
            },
            {
                "purposes": ["original", "master"],
                "produced_by": {"kind": "connector_run"},
                "components": [{"format": "mov"}],
            },
        ]
        assert logic._extract_format(reps) == "mov"

    def test_a_derived_representation_never_supplies_the_format(self):
        """The anti-rollup rule from the other end.

        There is deliberately NO first-representation fallback: a proxy downmixed
        to 44.1 kHz must not make the asset appear to *have* 44.1 kHz audio, and a
        proxy's container must not be presented as the asset's. `None` is the
        honest answer, and it is safe — a filter on a missing field matches
        nothing, so the asset is absent from a format facet rather than present
        under a proxy's format. The proxy's own facts live in Tier 2.
        """
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["proxy/viewing"],
                "produced_by": {"kind": "node_run"},
                "components": [{"format": "webm"}],
            }
        ]
        assert logic._extract_format(reps) is None

    def test_extract_format_none_when_absent(self):
        from workers.index_assets import logic

        assert logic._extract_format([]) is None
        assert (
            logic._extract_format(
                [
                    {
                        "purposes": ["source/original"],
                        "produced_by": {"kind": "connector_run"},
                        "components": [{}],
                    }
                ]
            )
            is None
        )

    def test_extract_thumbnail_requires_managed_location(self):
        from workers.index_assets import logic

        connector_thumb = [
            {
                "purposes": ["still/thumbnail"],
                "components": [{"locations": [{"uri": "s3://b/k.jpg", "origin": "connector"}]}],
            }
        ]
        assert logic._extract_thumbnail_path(connector_thumb) is None

    @pytest.mark.parametrize("purpose", ["still/thumbnail", "still/poster"])
    def test_extract_thumbnail_matches_displayable_still_subtypes(self, purpose):
        """A displayable still (``thumbnail``/``poster``) is a valid grid image.

        Matched by EXACT purpose, not a name prefix. Keying on a ``thumbnail`` name
        prefix used to break the moment purposes became ``type/subtype`` — and the
        symptom was an asset indexed with no thumbnail, which reads as missing
        artwork rather than as a bug. ``still/filmstrip`` is deliberately excluded —
        see ``test_extract_thumbnail_excludes_filmstrip``.
        """
        from workers.index_assets import logic

        reps = [
            {
                "purposes": [purpose],
                "components": [{"locations": [{"uri": "s3://b/x/y.jpg", "origin": "managed"}]}],
            }
        ]
        assert logic._extract_thumbnail_path(reps) == "/media/thumb/x/y.jpg"

    def test_extract_thumbnail_excludes_filmstrip(self):
        """A ``still/filmstrip`` is a frame-sequence PREFIX, never the grid image.

        Its production Location is a directory prefix (``.../v1/``); choosing it
        yields a ``/media/thumb/.../v1/`` path the media plane answers with 403.
        Even with an object-shaped key it must not be selected — only
        ``still/thumbnail``/``still/poster`` are grid images.
        """
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["still/filmstrip"],
                "components": [{"locations": [{"uri": "s3://b/x/y.jpg", "origin": "managed"}]}],
            }
        ]
        assert logic._extract_thumbnail_path(reps) is None

    def test_extract_thumbnail_ignores_a_non_still_purpose(self):
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["proxy/viewing"],
                "components": [{"locations": [{"uri": "s3://b/x/y.mp4", "origin": "managed"}]}],
            }
        ]
        assert logic._extract_thumbnail_path(reps) is None

    def test_extract_purposes_is_sorted_union(self):
        from workers.index_assets import logic

        reps = [
            {"purposes": ["proxy", "source/original"]},
            {"purposes": ["still/thumbnail", "proxy"]},
        ]
        assert logic._extract_purposes(reps) == ["proxy", "source/original", "still/thumbnail"]

    def test_extract_proxy_path_returns_managed_viewing_proxy(self):
        from workers.index_assets import logic

        reps = [
            {
                "purposes": ["proxy/viewing"],
                "components": [{"locations": [{"uri": "s3://b/x/proxy.mp4", "origin": "managed"}]}],
            }
        ]
        assert logic._extract_proxy_path(reps) == "/media/proxy/x/proxy.mp4"

    def test_extract_proxy_path_requires_managed_location(self):
        from workers.index_assets import logic

        connector_proxy = [
            {
                "purposes": ["proxy/viewing"],
                "components": [{"locations": [{"uri": "s3://b/k.mp4", "origin": "connector"}]}],
            }
        ]
        assert logic._extract_proxy_path(connector_proxy) is None

    @pytest.mark.parametrize("purpose", ["proxy/editing", "proxy/web", "source/original"])
    def test_extract_proxy_path_only_matches_viewing_proxy(self, purpose):
        """Exact ``proxy/viewing`` match — editing/web proxies are not the grid's
        default playable copy, and the source original is never delivered."""
        from workers.index_assets import logic

        reps = [
            {
                "purposes": [purpose],
                "components": [{"locations": [{"uri": "s3://b/x/y.mp4", "origin": "managed"}]}],
            }
        ]
        assert logic._extract_proxy_path(reps) is None


def test_a_generated_asset_is_findable_by_provider_model_and_prompt():
    """The asset doc carries facets OF its original representation's stamp."""
    from workers.index_assets.logic import _asset_provenance

    from shared_utilities import provenance as pv

    stamp = pv.stamp_for_model_write(
        saved_by="u-1",
        contributions=[
            {
                "invocationId": "job-1",
                "model": {
                    "id": "higgsfield-soul-v2",
                    "coordinate": "higgsfield/higgsfield-ai/soul/v2/standard",
                    "nameAtWrite": "Higgsfield SOUL V2",
                },
                "inlinePrompt": {"text": "a lighthouse keeper", "length": 19},
            }
        ],
        derived_from=[],
        written_at="2026-10-03T20:31:00Z",
    )
    reps = [
        {
            "representation_id": "rep-1",
            "purposes": ["source/original"],
            "produced_by": {"kind": "connector_run"},
            "provenance": stamp,
        },
        {
            "representation_id": "rep-proxy",
            "purposes": ["proxy/web"],
            "produced_by": {"kind": "pipeline_run"},
            "provenance": {"origin": "pipeline", "actor": {"kind": "pipeline", "id": "p"}},
        },
    ]
    facets = _asset_provenance(reps)
    assert facets["origin"] == "model"
    assert facets["provider_ids"] == ["higgsfield"]
    assert facets["model_names"] == ["Higgsfield SOUL V2"]
    assert facets["invocation_ids"] == ["job-1"]
    assert facets["inline_prompt_ids"] == [pv.inline_prompt("a lighthouse keeper")["id"]]
    assert _asset_provenance([]) == {}


def _live_core(timeline: dict | None) -> list[dict]:
    core = dict(_CORE_ROWS[0], connector_id="conn-1", source_ref="src-1")
    if timeline is not None:
        core["media_timeline"] = timeline
    return [core]


@pytest.mark.parametrize(
    ("end", "liveness"),
    [(None, "live"), ("1761200060000000000", "complete")],
)
@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_media_timeline_change_projects_the_open_or_complete_state(
    mock_repo, mock_gateway, end, liveness
):
    """The document carries the timeline's write-driven state, never the clock's `stalled`."""
    from decimal import Decimal

    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _live_core(
        {
            "start": "1761200000000000000",
            "head": "1761200060000000000",
            "end": end,
            # long ago: a read with the clock would say `stalled` for an open timeline
            "head_updated_at": "2020-01-01T00:00:00Z",
            "segment_duration": Decimal("6"),
        }
    )
    logic.process_event("evt", "t1", "AssetMediaTimelineChanged", {"asset_id": "a1"})

    doc = mock_gateway.index_asset.call_args.args[0]
    assert doc["media_timeline"] == {
        "start": "1761200000000000000",
        "head": "1761200060000000000",
        "end": end,
        "segment_duration": 6.0,
        "liveness": liveness,
    }
    # The Live facet: only an open timeline has a value; complete is every asset's default.
    assert doc["live_state"] == ("live" if liveness == "live" else None)


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_an_asset_without_a_timeline_carries_none(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS
    logic.process_event("evt", "t1", "AssetCreated", {"asset_id": "a1"})
    assert mock_gateway.index_asset.call_args.args[0]["media_timeline"] is None
    assert mock_gateway.index_asset.call_args.args[0]["live_state"] is None


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_source_facts_project_the_system_the_mark_and_the_display_object(mock_repo, mock_gateway):
    """The document carries where the asset came from; the connector id stays out of it."""
    from workers.index_assets import logic

    core = dict(
        _CORE_ROWS[0],
        source_facts={
            "system": "box",
            "connector_id": "box-conn",
            "file_id": "f-1",
            "version_id": "v-1",
            "path": "/Projects/Example/clip.mp4",
            "removed_at_source": True,
        },
    )
    mock_repo.get_asset_tree.return_value = [core]
    logic.process_event("evt", "t1", "AssetUpdated", {"asset_id": "a1"})

    doc = mock_gateway.index_asset.call_args.args[0]
    assert doc["source_system"] == "box"
    assert doc["removed_at_source"] is True
    assert doc["source"]["path"] == "/Projects/Example/clip.mp4"
    assert "connectorId" not in doc["source"]


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_an_asset_without_a_source_carries_none(mock_repo, mock_gateway):
    from workers.index_assets import logic

    mock_repo.get_asset_tree.return_value = _CORE_ROWS
    logic.process_event("evt", "t1", "AssetCreated", {"asset_id": "a1"})
    doc = mock_gateway.index_asset.call_args.args[0]
    assert doc["source"] is None and doc["source_system"] is None
    assert doc["removed_at_source"] is None


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_members_and_facets_carry_active_renditions_only(mock_repo, mock_gateway):
    """Design one member per active representation, removed renditions gone
    from every field (purposes included), and the flat rendition facets."""
    from workers.index_assets import logic

    def _rendition(rep_id, purposes, status, codec):
        return {
            "entity_type": "representation",
            "representation_id": rep_id,
            "purposes": purposes,
            "structure": "multi_track_package",
            "status": status,
            "technical": {
                "format": "mpegts",
                "video": {"codec": codec, "width": 1920, "height": 1080},
            },
            "source_rendition": {"external_id": rep_id, "state": "growing", "playing": True},
        }

    mock_repo.get_asset_tree.return_value = [
        _CORE_ROWS[0],
        _rendition("rep-rend-a", ["proxy/viewing"], "active", "video/h264"),
        _rendition("rep-rend-b", ["proxy/web"], "removed", "video/hevc"),
    ]
    logic.process_event("evt", "t1", "AssetSourceRenditionsChanged", {"asset_id": "a1"})

    doc = mock_gateway.index_asset.call_args.args[0]
    assert [m["representation_id"] for m in doc["representations"]] == ["rep-rend-a"]
    assert doc["representations"][0]["video"]["codec"] == "video/h264"
    assert "components" not in doc["representations"][0]
    assert doc["purposes"] == ["proxy/viewing"]
    assert doc["rendition_codecs"] == ["video/h264"]
    assert doc["rendition_resolutions"] == ["1920x1080"]
    assert doc["rendition_count"] == 1
    assert doc["audio_dialogue"] is None
