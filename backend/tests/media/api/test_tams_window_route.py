"""``GET /media/tams/{assetId}/window`` end to end, with the playback route's fakes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from tests.media.api import test_tams_playback_route as playback
from tests.media.api.test_tams_playback_route import (
    API,
    ASSET,
    FLOW,
    HOUR,
    NS,
    T0,
    TOKEN,
    FakeStore,
    asset_detail,
)

#: The playback route's fixture (fake platform APIs, fake store), reused as is.
env = playback.env

URL = "https://store-bucket.s3.us-east-1.amazonaws.com/seg"
PATH = f"/media/tams/{ASSET}/window"
RUN = "0a1b2c3d-run"
SIGNED_AT = "20261103T120000Z"
EXPIRES = int(datetime(2026, 11, 3, 12, 0, 0, tzinfo=UTC).timestamp()) + 3600


def _segment(start: int, end: int, name: str | None = None):
    name = name or f"s{start}"
    query = f"X-Amz-Date={SIGNED_AT}&X-Amz-Expires=3600&X-Amz-Signature=s"
    return {
        "object_id": name,
        "timerange": f"[{T0 + start}:0_{T0 + end}:0)",
        "get_urls": [
            {"url": f"{URL}/{name}?{query}", "presigned": True},
            {"url": f"s3://store-bucket/{name}", "presigned": False},
        ],
    }


def _event(query=None, headers=None):
    headers = {"Authorization": TOKEN, **(headers or {})}
    return {
        "httpMethod": "GET",
        "path": PATH,
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
            "path": f"/v1{PATH}",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def get(query=None, headers=None):
    import routes.tams_window  # noqa: F401 — registers the route
    from handler import handler

    response = handler(_event(query, headers), MagicMock())
    out = {k.lower(): v for k, v in (response.get("headers") or {}).items()}
    for k, v in (response.get("multiValueHeaders") or {}).items():
        out.setdefault(k.lower(), v[0] if isinstance(v, list) else v)
    body = json.loads(response.get("body") or "null")
    return response["statusCode"], out, body


def _hour(api, *, first: int = T0):
    """The asset is a complete hour cut from the source: [first, first + 1 h)."""
    start, end = str(first * NS), str((first + HOUR) * NS)
    api.asset = (
        200,
        {
            "data": asset_detail(
                derivation={"range": {"start": start, "end": end}},
                mediaTimeline={"start": start, "head": end, "end": end},
            )
        },
    )


@pytest.fixture
def store_pages(monkeypatch):
    """Segment pages every store the route builds will answer, in order."""
    pages: list = []
    original = FakeStore.__init__

    def init(self, config):
        original(self, config)
        self.pages = pages

    monkeypatch.setattr(FakeStore, "__init__", init)
    return pages


def _segments_call(stores):
    return next(c for c in stores[0].calls if c[0].endswith("/segments"))


class TestWindow:
    def test_a_complete_hour_plays_its_first_span(self, env, store_pages):
        api, stores, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6), _segment(6, 12)], None))
        status, headers, body = get()
        assert status == 200, body
        data = body["data"]
        assert data["assetId"] == ASSET and data["flowId"] == FLOW
        assert (data["startMs"], data["endMs"]) == (0, 600_000)
        assert [(s["s"], s["d"]) for s in data["segments"]] == [(0, 6000), (6000, 6000)]
        assert all(s["url"].startswith(f"{URL}/") for s in data["segments"])
        assert data["hasEarlier"] is False and data["hasLater"] is True
        assert data["growing"] is False and data["reason"] is None
        assert data["expiresAt"] == EXPIRES
        # presigned URLs in the body: never kept, and the answer depends on who asked
        assert headers["cache-control"] == "private, no-store"
        assert headers["vary"] == "Authorization"
        # the store was asked for the window only, presigned
        path, params = _segments_call(stores)
        assert path == f"/flows/{FLOW}/segments"
        assert params["timerange"] == f"[{T0}:0_{T0 + 600}:0)"
        assert params["presigned"] == "true"

    def test_a_moment_starts_the_window_there(self, env, store_pages):
        api, stores, _ = env
        _hour(api)
        store_pages.append(([_segment(1800, 1806)], None))
        status, _, body = get({"startMs": "1800000", "spanSeconds": "120"})
        assert status == 200, body
        data = body["data"]
        assert (data["startMs"], data["endMs"]) == (1_800_000, 1_920_000)
        assert data["segments"][0]["s"] == 1_800_000
        assert data["hasEarlier"] is True and data["hasLater"] is True
        assert _segments_call(stores)[1]["timerange"] == f"[{T0 + 1800}:0_{T0 + 1920}:0)"

    def test_a_growing_source_plays_the_span_before_its_head(self, env, store_pages):
        api, stores, _ = env
        head = T0 + 5 * HOUR
        timeline = {"start": str(T0 * NS), "head": str(head * NS), "end": None}
        api.asset = (200, {"data": asset_detail(mediaTimeline=timeline)})
        store_pages.append(([_segment(5 * HOUR - 6, 5 * HOUR)], None))
        status, _, body = get()
        assert status == 200, body
        data = body["data"]
        assert data["growing"] is True
        assert (data["startMs"], data["endMs"]) == ((5 * HOUR - 600) * 1000, 5 * HOUR * 1000)
        assert data["hasEarlier"] is True and data["hasLater"] is False
        assert _segments_call(stores)[1]["timerange"] == f"[{head - 600}:0_{head}:0)"

    def test_a_window_outside_the_asset_is_empty_not_an_error(self, env):
        api, _, _ = env
        _hour(api)
        status, _, body = get({"startMs": str(2 * HOUR * 1000)})
        assert status == 200, body
        assert body["data"]["segments"] == [] and body["data"]["reason"] == "outside"

    def test_no_flow_with_media_in_the_window(self, env):
        api, _, _ = env
        _hour(api, first=T0 - 9 * HOUR)  # before any of the store's flows begin
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["segments"] == [] and body["data"]["reason"] == "no_media"

    def test_a_flow_with_no_segments_in_the_window_has_no_media(self, env):
        api, _, _ = env
        _hour(api)
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["flowId"] == FLOW
        assert body["data"]["segments"] == [] and body["data"]["reason"] == "no_media"

    def test_a_flow_that_is_not_mpeg_ts_is_not_handed_out(self, env, store_pages, monkeypatch):
        api, _, _ = env
        _hour(api)
        original = FakeStore.get_page

        def get_page(self, path, params=None):
            answer, link = original(self, path, params)
            if path == "/flows":
                answer = [{**f, "container": "video/mp4"} for f in answer]
            return answer, link

        monkeypatch.setattr(FakeStore, "get_page", get_page)
        store_pages.append(([_segment(0, 6)], None))
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["segments"] == [] and body["data"]["reason"] == "container"

    def test_a_bad_query_is_refused(self, env):
        api, _, _ = env
        _hour(api)
        status, _, body = get({"startMs": "soon"})
        assert status == 400 and body["error"]["code"] == "PLAYBACK_WINDOW_INVALID"

    def test_an_asset_the_viewer_cannot_read_passes_through(self, env):
        api, _, _ = env
        api.asset = (403, {"error": {"code": "FORBIDDEN", "message": "no"}})
        status, _, body = get()
        assert status == 403 and body["error"]["code"] == "FORBIDDEN"

    def test_an_asset_that_is_not_a_live_source_is_absent(self, env):
        api, _, _ = env
        api.asset = (200, {"data": {"assetId": ASSET}})
        assert get()[0] == 404

    def test_a_token_the_assets_service_refuses_is_refused_here(self, env, store_pages):
        api, stores, _ = env
        api.asset = (401, {"error": {"code": "UNAUTHORIZED", "message": "expired"}})
        store_pages.append(([_segment(0, 6)], None))
        status, _, body = get()
        assert status == 401 and "segments" not in json.dumps(body)
        assert stores == []  # the store is never read for a caller who was not admitted

    def test_a_request_without_a_token_never_reaches_the_asset_or_the_store(self, env):
        import routes.tams_window  # noqa: F401 — registers the route
        from handler import handler

        api, stores, _ = env
        event = _event()
        event["headers"] = {}
        event["multiValueHeaders"] = {}
        assert handler(event, MagicMock())["statusCode"] == 401
        assert api.calls == [] and stores == []


class TestGatewayCaller:
    """A call through the agent gateway names its user by its run, not its token."""

    def test_the_run_id_is_forwarded_to_the_viewer_check(self, env, store_pages):
        api, _, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6)], None))
        assert get(headers={"x-ml-run-id": RUN})[0] == 200
        asset_call = api.calls[0]
        assert asset_call["url"] == f"{API}/assets/{ASSET}?fields=core"
        assert asset_call["headers"]["Authorization"] == TOKEN
        assert asset_call["headers"]["X-ML-Run-Id"] == RUN

    def test_a_browser_call_forwards_no_run_id(self, env, store_pages):
        api, _, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6)], None))
        get()
        assert "X-ML-Run-Id" not in api.calls[0]["headers"]

    def test_one_runs_admission_never_answers_for_another_run(self, env, store_pages):
        """The gateway's token is the same for every user: the viewer check is cached
        per (token, run), so a second run is checked itself and its refusal stands."""
        api, _, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6)], None))
        assert get(headers={"X-ML-Run-Id": RUN})[0] == 200
        api.asset = (403, {"error": {"code": "FORBIDDEN", "message": "no"}})
        assert get(headers={"X-ML-Run-Id": "another-run"})[0] == 403
        asked = [c["headers"].get("X-ML-Run-Id") for c in api.calls if "/assets/" in c["url"]]
        assert asked == [RUN, "another-run"]

    def test_a_malformed_run_id_is_not_forwarded(self, env, store_pages):
        api, _, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6)], None))
        get(headers={"X-ML-Run-Id": "bad id with spaces"})
        assert "X-ML-Run-Id" not in api.calls[0]["headers"]
