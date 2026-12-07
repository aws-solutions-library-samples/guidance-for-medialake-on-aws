"""``POST /search`` caller-side shaping at the route: ``types`` and ``fields``.

``types`` narrows the kinds a request returns (the assets page asks for ``asset`` only, so
an empty-query, date-sorted page is not filled with moments). ``fields`` projects each item
down to what the caller's Fields menu shows, always keeping the identity fields.

Reuses the per-channel harness from ``test_content_search_field_sort``: a profile with an
``assets`` channel over ``asset`` and a ``segments`` channel over ``segment``.
"""

from __future__ import annotations

import json

from tests.search.api.routes.test_content_search_field_sort import (
    TITLE,
    _api_event,
    _data,
    _post,
    _stage,
)

#: The per-channel `wired` fixture lives with the field-sort tests; loaded as a plugin so
#: it is shared without re-declaring (and shadowing) its name here.
pytest_plugins = ["tests.search.api.routes.test_content_search_field_sort"]


def _requests(gateway) -> dict:
    return {r.channel_id: r for r in gateway.execute_channels.call_args.args[0]}


def _post_with_query(body: dict, query: dict):
    from handler import app

    event = _api_event(body)
    event["queryStringParameters"] = query
    return app.resolve(event, None)


class TestTypes:
    def test_asset_only_skips_the_segment_channel_with_a_named_reason(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a", "b"], kind="asset")
        _stage("segments", ["c"])

        resp = _post({"sort": TITLE, "order": "asc", "types": ["asset"]})

        assert resp["statusCode"] == 200
        requests = _requests(gateway)
        assert requests["assets"].dispatchable
        assert not requests["segments"].dispatchable
        assert requests["segments"].skip_reason == "typeNotRequested"
        kinds = {item["documentKind"] for item in _data(resp)["items"]}
        assert kinds == {"asset"}

    def test_types_is_read_from_the_query_string_when_the_body_omits_it(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a"], kind="asset")
        _stage("segments", ["c"])

        resp = _post_with_query({"sort": TITLE}, {"types": "asset"})

        assert resp["statusCode"] == 200
        assert not _requests(gateway)["segments"].dispatchable

    def test_the_body_wins_over_the_query_string(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a"], kind="asset")
        _stage("segments", ["c"])

        _post_with_query({"sort": TITLE, "types": "segment"}, {"types": "asset"})

        requests = _requests(gateway)
        assert requests["segments"].dispatchable
        assert not requests["assets"].dispatchable

    def test_plural_target_spelling_is_accepted(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a"], kind="asset")

        resp = _post({"sort": TITLE, "types": "assets"})

        assert resp["statusCode"] == 200
        assert not _requests(gateway)["segments"].dispatchable

    def test_no_types_searches_every_kind_the_profile_targets(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a"], kind="asset")
        _stage("segments", ["c"])

        _post({"sort": TITLE})

        requests = _requests(gateway)
        assert requests["assets"].dispatchable and requests["segments"].dispatchable

    def test_an_unknown_type_is_a_400(self, wired):
        resp = _post({"sort": TITLE, "types": ["asset", "video"]})
        assert resp["statusCode"] == 400
        assert "video" in json.loads(resp["body"])["error"]["message"]

    def test_a_type_the_profile_does_not_search_is_a_400_not_an_empty_page(self, wired):
        resp = _post({"sort": TITLE, "types": ["entity"]})
        assert resp["statusCode"] == 400

    def test_a_non_string_list_is_a_400(self, wired):
        resp = _post({"sort": TITLE, "types": [1]})
        assert resp["statusCode"] == 400

    def test_relevance_cache_key_differs_with_types(self, wired):
        """An assets-only ordering and a blended one must never share a cached set."""
        _store, _gateway, result_store = wired
        _stage("assets", ["a", "b"], kind="asset")
        _stage("segments", ["c", "d"])

        _post({"q": "x", "pageSize": 1})
        _post({"q": "x", "pageSize": 1, "types": ["asset"]})

        keys = [call.args[0].key for call in result_store.save.call_args_list]
        assert len(keys) == 2 and keys[0] != keys[1]


class TestFields:
    def test_items_are_projected_and_keep_their_identity(self, wired):
        _stage("assets", ["a"], kind="asset")

        resp = _post({"sort": TITLE, "types": ["asset"], "fields": ["title"]})

        assert resp["statusCode"] == 200
        (item,) = _data(resp)["items"]
        # `value` is on the staged row but was not asked for.
        assert "value" not in item
        assert item["documentKind"] == "asset"
        assert item["assetId"] == "a0"
        assert item["docId"] == "tnt_0000000000000001:assets:0"

    def test_camel_case_field_names_are_accepted(self, wired):
        _stage("assets", ["a"], kind="asset")
        resp = _post({"sort": TITLE, "types": ["asset"], "fields": ["thumbnailPath", "createdAt"]})
        assert resp["statusCode"] == 200

    def test_fields_from_the_query_string_are_comma_separated(self, wired):
        _stage("assets", ["a"], kind="asset")
        resp = _post_with_query({"sort": TITLE, "types": ["asset"]}, {"fields": "title,tags"})
        assert resp["statusCode"] == 200
        assert "value" not in _data(resp)["items"][0]

    def test_a_field_no_searched_projection_maps_is_a_400(self, wired):
        resp = _post({"sort": TITLE, "types": ["asset"], "fields": ["notAField"]})
        assert resp["statusCode"] == 400

    def test_a_segment_only_field_is_refused_when_only_assets_are_searched(self, wired):
        """`speaker` lives in the segment projection, and this request narrowed it away."""
        resp = _post({"sort": TITLE, "types": ["asset"], "fields": ["speaker"]})
        assert resp["statusCode"] == 400

    def test_no_fields_returns_whole_documents(self, wired):
        _stage("assets", ["a"], kind="asset")
        resp = _post({"sort": TITLE, "types": ["asset"]})
        assert _data(resp)["items"][0]["value"] == "a"

    def test_relevance_path_items_are_projected_too(self, wired):
        _store, gateway, _result = wired
        _stage("assets", ["a"], kind="asset")
        gateway.fetch_documents.side_effect = lambda refs: {
            doc_id: {
                "document_kind": "asset",
                "asset_id": "a0",
                "doc_id": doc_id,
                "title": "T",
                "value": "hidden",
            }
            for _index, doc_id in refs
        }

        resp = _post({"q": "x", "types": ["asset"], "fields": ["title"]})

        assert resp["statusCode"] == 200
        items = _data(resp)["items"]
        assert items, "the relevance path returned no items, so nothing was checked"
        for item in items:
            assert "value" not in item
            assert item["title"] == "T"


class TestNativeCamelCaseFields:
    def test_a_lane_field_is_addressed_under_its_namespace(self, wired):
        """A lane's field lives at ``metadata.{namespace}.{field}``
        (the path its block mapping was generated for), and keeps its own spelling —
        the seeded ``video.shots`` lane spells ``shotIndex`` in camelCase. The top-level
        ``metadata`` head is mapped on the segment projection, so the dotted path is
        accepted; a bare ``shotIndex`` at the top level no longer names anything."""
        _stage("segments", ["c"])
        resp = _post(
            {"sort": TITLE, "types": ["segment"], "fields": ["metadata.video.shots.shotIndex"]}
        )
        assert resp["statusCode"] == 200
        resp = _post({"sort": TITLE, "types": ["segment"], "fields": ["shotIndex"]})
        assert resp["statusCode"] == 400
