"""Tests for the read-time entity art resolver (routes/thumbnail_resolution.py).

Precedence per entity: the type's ``thumbnail_field`` binding (explicit key
art) → the primary asset's projection art — thumbnail AND asset type, ONE
batch OpenSearch call for the whole page → nothing (monogram). Plus the batch
gateway's own matching + degrade rules.

The asset TYPE rules matter as much as the precedence: key art is a curated
image and must never carry a type (a card must not arm a player over it), while
a primary VIDEO asset carries its type even before the pipeline has produced a
poster — playable-with-blank-poster beats a monogram.

"""

from unittest.mock import MagicMock, patch

from routes.thumbnail_resolution import EntityArt, resolve_entity_art


def _person_type_row(thumbnail_field: str | None = "portrait") -> dict:
    return {
        "entity_type_id": "person",
        "title_field": "name",
        "thumbnail_field": thumbnail_field,
    }


def _repo(type_rows: list[dict] | None = None) -> MagicMock:
    repo = MagicMock()
    repo.list_entity_types.return_value = type_rows if type_rows is not None else []
    return repo


def _item(entity_id: str, *, primary: str | None = None, metadata: dict | None = None) -> dict:
    item: dict = {
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": "Ada",
        "metadata": metadata or {},
    }
    if primary:
        item["primary_asset_id"] = primary
    return item


class TestResolveEntityArt:
    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_key_art_binding_wins_over_primary_asset(self, mock_links):
        """An explicit key-art value short-circuits — no projection lookup for it."""
        mock_links.return_value = {}

        items = [
            _item(
                "e-art",
                primary="a-1",
                metadata={"sch-person": {"portrait": "/media/thumb/t/curated/320.webp"}},
            )
        ]
        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", items)

        assert result["e-art"].thumbnail == "/media/thumb/t/curated/320.webp"
        # The key-art entity never reaches the batch lookup.
        mock_links.assert_called_once_with("tenant-1", {})

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_key_art_never_carries_an_asset_type(self, mock_links):
        """Key art is a curated IMAGE. Whatever the primary asset's type is, art
        that came from the binding must not advertise it — a card arming a
        player over a curator's chosen still is the bug this pins out."""
        mock_links.return_value = {}

        items = [
            _item(
                "e-art",
                primary="a-video",
                metadata={"sch-person": {"portrait": "/media/thumb/t/curated/320.webp"}},
            )
        ]
        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", items)

        assert result["e-art"].asset_type is None
        assert result["e-art"].asset_id is None

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_primary_asset_art_fills_the_gap_with_type_and_id(self, mock_links):
        mock_links.return_value = {
            "e-1": {"thumbnail": "/media/thumb/t/a-9/320.webp", "asset_type": "video"}
        }

        result = resolve_entity_art(
            _repo([_person_type_row()]), "tenant-1", [_item("e-1", primary="a-9")]
        )

        assert result["e-1"] == EntityArt(
            thumbnail="/media/thumb/t/a-9/320.webp", asset_type="video", asset_id="a-9"
        )
        mock_links.assert_called_once_with("tenant-1", {"e-1": "a-9"})

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_a_posterless_video_primary_is_still_typed_art(self, mock_links):
        """No thumbnail yet (pipeline lag) but the type is known: the card can
        render a playable dark poster instead of a monogram."""
        mock_links.return_value = {"e-1": {"thumbnail": None, "asset_type": "video"}}

        result = resolve_entity_art(
            _repo([_person_type_row()]), "tenant-1", [_item("e-1", primary="a-9")]
        )

        assert result["e-1"] == EntityArt(thumbnail=None, asset_type="video", asset_id="a-9")

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_no_key_art_and_no_primary_is_an_honest_miss(self, mock_links):
        mock_links.return_value = {}

        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", [_item("e-plain")])

        assert result.get("e-plain") is None

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_non_string_binding_values_are_absent_not_rendered(self, mock_links):
        """An object/array at the binding must fall through, never stringify."""
        mock_links.return_value = {
            "e-1": {"thumbnail": "/media/thumb/t/a-1/320.webp", "asset_type": "image"}
        }

        items = [_item("e-1", primary="a-1", metadata={"sch-person": {"portrait": {"x": 1}}})]
        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", items)

        assert result["e-1"].thumbnail == "/media/thumb/t/a-1/320.webp"

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_the_map_choice_beats_the_primary_asset_and_resolves_to_no_thumbnail(self, mock_links):
        """``MAP_KEY_ART`` in the key-art slot is the curator choosing the entity's own
        map over its assets. It must (a) short-circuit like any key art — the located
        entity with photos was showing its photos, and this is the lever that stops
        that — and (b) resolve to NO thumbnail, because the value is not an image path
        and every consumer hands ``thumbnail`` to an ``<img>``."""
        from domain.key_art import MAP_KEY_ART

        mock_links.return_value = {}

        items = [
            _item("e-loc", primary="a-photo", metadata={"sch-person": {"portrait": MAP_KEY_ART}})
        ]
        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", items)

        assert result["e-loc"] == EntityArt()
        assert result["e-loc"].thumbnail is None
        # The primary asset is never consulted for it.
        mock_links.assert_called_once_with("tenant-1", {})

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_the_map_choice_is_recognised_in_the_pre_resolved_index_field_too(self, mock_links):
        """Search mode carries the same value through ``key_art_thumbnail``; browse and
        search must agree, so the sentinel must not leak as a string there either."""
        from domain.key_art import MAP_KEY_ART

        mock_links.return_value = {}
        index_doc = {
            "entity_id": "e-loc",
            "entity_type_id": "person",
            "name": "Paris",
            "key_art_thumbnail": MAP_KEY_ART,
            "primary_asset_id": "a-photo",
        }

        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", [index_doc])

        assert result["e-loc"] == EntityArt()
        mock_links.assert_called_once_with("tenant-1", {})

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_one_type_catalog_read_per_partition_for_the_whole_page(self, mock_links):
        """The page makes ONE list_entity_types read per partition, not one per entity."""
        mock_links.return_value = {}
        repo = _repo([_person_type_row()])

        items = [_item(f"e-{i}") for i in range(25)]
        resolve_entity_art(repo, "tenant-1", items)

        partitions = [call.args[0] for call in repo.list_entity_types.call_args_list]
        assert partitions == ["tenant-1", "SYSTEM"]

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_empty_page_makes_no_reads(self, mock_links):
        repo = _repo()
        assert resolve_entity_art(repo, "tenant-1", []) == {}
        repo.list_entity_types.assert_not_called()
        mock_links.assert_not_called()


class TestAssetLinkArtGateway:
    """The batch gateway's matching + degrade rules (infra/search_gateway.py)."""

    @patch("infra.search_gateway._client")
    def test_only_the_entitys_own_primary_matches(self, mock_client):
        """Terms filters cross-match shared assets; the pair check must not."""
        from infra.search_gateway import asset_link_art

        mock_client.return_value.search.return_value = {
            "hits": {
                "hits": [
                    # e-1's primary is a-1: counts.
                    {
                        "_source": {
                            "target_id": "e-1",
                            "source_id": "a-1",
                            "source_display": {
                                "thumbnail": "/media/thumb/t/a-1/320.webp",
                                "type": "image",
                            },
                        }
                    },
                    # e-2 also links a-1, but its primary is a-2: must NOT count.
                    {
                        "_source": {
                            "target_id": "e-2",
                            "source_id": "a-1",
                            "source_display": {
                                "thumbnail": "/media/thumb/t/a-1/320.webp",
                                "type": "image",
                            },
                        }
                    },
                ]
            }
        }

        result = asset_link_art("tnt_0123456789abcdef", {"e-1": "a-1", "e-2": "a-2"})

        # The ART fields only: this row is about PAIRING (an entity must not pick up
        # another entity's primary), and the mapping also carries the edge the art came
        # through, which `test_search_gateway_asset_link_thumbnails.py` owns.
        assert set(result) == {"e-1"}
        assert result["e-1"]["thumbnail"] == "/media/thumb/t/a-1/320.webp"
        assert result["e-1"]["asset_type"] == "image"

    @patch("infra.search_gateway._client")
    def test_a_duplicate_doc_with_a_thumbnail_upgrades_one_without(self, mock_client):
        """The same (entity, asset) pair projects once per relationship type, and
        only ordering luck decides which doc arrives first — a thumbnail-less
        duplicate must not shadow the one that has the poster."""
        from infra.search_gateway import asset_link_art

        mock_client.return_value.search.return_value = {
            "hits": {
                "hits": [
                    {
                        "_source": {
                            "target_id": "e-1",
                            "source_id": "a-1",
                            "source_display": {"thumbnail": None, "type": "video"},
                        }
                    },
                    {
                        "_source": {
                            "target_id": "e-1",
                            "source_id": "a-1",
                            "source_display": {
                                "thumbnail": "/media/thumb/t/a-1/320.webp",
                                "type": "video",
                            },
                        }
                    },
                ]
            }
        }

        result = asset_link_art("tnt_0123456789abcdef", {"e-1": "a-1"})

        assert result["e-1"]["thumbnail"] == "/media/thumb/t/a-1/320.webp"
        assert result["e-1"]["asset_type"] == "video"

    @patch("infra.search_gateway._client")
    def test_search_fault_degrades_to_monograms_never_a_500(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.return_value.search.side_effect = RuntimeError("index_not_found_exception")

        assert asset_link_art("tnt_0123456789abcdef", {"e-1": "a-1"}) == {}

    @patch("infra.search_gateway._client")
    def test_empty_wanted_makes_no_search(self, mock_client):
        from infra.search_gateway import asset_link_art

        assert asset_link_art("tnt_0123456789abcdef", {}) == {}
        mock_client.assert_not_called()

    @patch("infra.search_gateway._client")
    def test_tenant_term_is_always_on_the_query(self, mock_client):
        """Tenant isolation is structural on every read of the shared index."""
        from infra.search_gateway import asset_link_art

        mock_client.return_value.search.return_value = {"hits": {"hits": []}}
        asset_link_art("tnt_0123456789abcdef", {"e-1": "a-1"})

        body = mock_client.return_value.search.call_args.kwargs["body"]
        assert {"term": {"tenant_id": "tnt_0123456789abcdef"}} in body["query"]["bool"]["filter"]


class TestSearchModeResolvesExplicitKeyArtToo:
    """Browse mode and search mode must resolve the SAME image for the same entity.

    Browse passes DynamoDB rows, which carry ``metadata``, so the Presentation
    ``thumbnail_field`` binding is walked live. Search passes entities-index documents,
    which deliberately do NOT carry ``metadata`` (indexing author-defined tenant keys
    invites a dynamic-mapping explosion), so arm 1 could never hit there: a curator's
    chosen key art showed while browsing and the primary asset's thumbnail while
    searching. The indexer pre-resolves the binding into ``key_art_thumbnail``.
    """

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_the_pre_resolved_field_wins_like_a_live_binding_would(self, mock_links):
        mock_links.return_value = {}
        # An index document: no `metadata`, but the indexer resolved the binding for us.
        index_doc = {
            "entity_id": "e-1",
            "entity_type_id": "person",
            "name": "Ada",
            "key_art_thumbnail": "/media/thumb/t/curated/320.webp",
            "primary_asset_id": "a-1",
        }

        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", [index_doc])

        # The curator's choice, NOT the primary asset — and it short-circuits, so the
        # entity never reaches the batch projection lookup.
        assert result["e-1"].thumbnail == "/media/thumb/t/curated/320.webp"
        assert result["e-1"].asset_type is None
        mock_links.assert_called_once_with("tenant-1", {})

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_falls_through_to_the_primary_asset_when_there_is_no_key_art(self, mock_links):
        mock_links.return_value = {
            "e-1": {"thumbnail": "/media/thumb/t/a-9/320.webp", "asset_type": "video"}
        }
        index_doc = {
            "entity_id": "e-1",
            "entity_type_id": "person",
            "name": "Ada",
            "key_art_thumbnail": None,
            "primary_asset_id": "a-9",
        }

        result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", [index_doc])

        # A null pre-resolved field must not short-circuit the precedence chain.
        assert result["e-1"] == EntityArt(
            thumbnail="/media/thumb/t/a-9/320.webp", asset_type="video", asset_id="a-9"
        )

    @patch("routes.thumbnail_resolution.asset_link_art")
    def test_blank_and_whitespace_are_treated_as_absent(self, mock_links):
        mock_links.return_value = {}
        for blank in ("", "   "):
            doc = {
                "entity_id": "e-1",
                "entity_type_id": "person",
                "name": "Ada",
                "key_art_thumbnail": blank,
            }
            # No primary either, so a blank leaking through as a value would surface here
            # as art that should not exist.
            result = resolve_entity_art(_repo([_person_type_row()]), "tenant-1", [doc])
            assert result.get("e-1") is None
