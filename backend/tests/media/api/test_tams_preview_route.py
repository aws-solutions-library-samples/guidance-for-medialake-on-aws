"""``GET /media/tams/preview/{integrationId}/...`` end to end, with fakes.

The integrations API is faked at ``source_reads.transport`` (signing is real, with static
fake credentials); Secrets Manager and the store client are faked at ``tams_store``'s
seams. The fake store answers the TAMS calls the preview makes and records each one, so
the tests can count store reads and check every segments query's bounds.
"""

from __future__ import annotations

import json
import time
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import pytest

NS = 1_000_000_000
TAI = 37
API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
TENANT = "tenant-1"
INTEGRATION = "0b8f6a2e-1111-4222-8333-944445555666"
OTHER_INTEGRATION = "0b8f6a2e-1111-4222-8333-000000000000"
SOURCE = "aedfa17e-0000-4000-8000-000000000001"
VIDEO_SOURCE = "aedfa17e-0000-4000-8000-000000000002"
AUDIO_SOURCE = "aedfa17e-0000-4000-8000-000000000003"
ELSEWHERE = "aedfa17e-0000-4000-8000-0000000000ff"
FLOW = "087bd52b-0000-4000-8000-000000000001"
VIDEO = "86430d89-0000-4000-8000-000000000002"
AUDIO = "f5e4ac2e-0000-4000-8000-000000000003"
FOREIGN = "0d141ae1-0000-4000-8000-0000000000ff"
W = 3600
SEG = 6
PERMS = "connectors:create"
BASE = f"/media/tams/preview/{INTEGRATION}/{SOURCE}"


def now_media() -> int:
    """Wall time as TAI media seconds (what a TAMS store stamps)."""
    return int(time.time()) + TAI


def iso_ago(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))


class FakeApi:
    def __init__(self):
        self.resolve = {
            INTEGRATION: (
                200,
                {
                    "data": {
                        "provider": "tams",
                        "type": "storage_connector",
                        "secretArn": "arn:secret",
                        "versionStage": "AWSCURRENT",
                    }
                },
            ),
        }
        self.calls: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers)})
        for integration, answer in self.resolve.items():
            if method == "POST" and url == f"{API}/integrations/{integration}/resolve":
                status, payload = answer
                return status, json.dumps(payload).encode()
        if method == "POST" and url.endswith("/resolve"):
            return 404, json.dumps(
                {"error": {"code": "INTEGRATION_NOT_FOUND", "message": "no"}}
            ).encode()
        raise AssertionError(f"unexpected platform call {method} {url}")


class FakeStore:
    """A store holding one Source, built per test by :func:`muxed`, :func:`split`, ..."""

    def __init__(self, config):
        self.config = config
        self.calls: list[tuple[str, dict]] = []
        self.sources: dict[str, dict] = {}
        self.flows: dict[str, dict] = {}
        self.listed: dict[str, list[str]] = {}
        #: segments per flow: (start s, end s)
        self.segments: dict[str, list[tuple[int, int]]] = {}
        self.source_pages: list[tuple[list, str | None]] = []
        self.page_size = 300

    def get_page(self, path, params=None):
        params = dict(params or {})
        self.calls.append((path, params))
        if path == "/sources":
            if self.source_pages:
                return self.source_pages.pop(0)
            return list(self.sources.values()), None
        if path.startswith("/sources/"):
            sid = path.removeprefix("/sources/")
            if sid in self.sources:
                return self.sources[sid], None
            raise _not_found()
        if path == "/flows":
            sid = params.get("source_id")
            return [self.flows[f] for f in self.listed.get(sid, [])], None
        if path.endswith("/segments"):
            fid = path.removeprefix("/flows/").removesuffix("/segments")
            return self._segments(fid, params)
        fid = path.removeprefix("/flows/")
        if fid in self.flows:
            return self.flows[fid], None
        raise _not_found()

    def _segments(self, fid, params):
        from domain.tams_scope import parse_timerange

        items = list(self.segments.get(fid, []))
        span = parse_timerange(params.get("timerange"))
        lo = span.start if span.start is not None else -(2**62)
        hi = span.end if span.end is not None else 2**62
        items = [s for s in items if s[1] * NS > lo and s[0] * NS < hi]
        if params.get("reverse_order") == "true":
            items.reverse()
        limit = int(params.get("limit") or self.page_size)
        return [
            {
                "object_id": f"o{start}",
                "timerange": f"[{start}:0_{end}:0)",
                "get_urls": [
                    {"url": f"s3://bucket/o{start}", "presigned": False},
                    {"url": f"https://bucket/o{start}?X-Amz-Signature=sig", "presigned": True},
                ],
            }
            for start, end in items[:limit]
        ], None

    # ---- what the tests read
    def segment_calls(self):
        return [(p, q) for p, q in self.calls if p.endswith("/segments")]


def _not_found():
    from shared_utilities.http_exceptions import HttpClientError

    exc = HttpClientError("not found")
    exc.upstream_status_code = 404
    return exc


def segs(start: int, end: int) -> list[tuple[int, int]]:
    return [(t, t + SEG) for t in range(start, end, SEG)]


def muxed(store: FakeStore, start: int, end: int, *, updated_ago: float | None, tags=None):
    """A muxed root that collects its members and carries the segments itself."""
    store.sources[SOURCE] = {
        "id": SOURCE,
        "label": "Programme",
        "source_collection": [{"id": VIDEO_SOURCE}, {"id": AUDIO_SOURCE}],
    }
    store.flows[VIDEO] = {"id": VIDEO, "source_id": VIDEO_SOURCE}
    store.flows[AUDIO] = {"id": AUDIO, "source_id": AUDIO_SOURCE}
    root = {
        "id": FLOW,
        "source_id": SOURCE,
        "tags": tags if tags is not None else {},
        "flow_collection": [{"id": VIDEO, "role": "video"}, {"id": AUDIO, "role": "audio"}],
    }
    if updated_ago is not None:
        root["segments_updated"] = iso_ago(updated_ago)
    store.flows[FLOW] = root
    store.listed[SOURCE] = [FLOW]
    store.segments[FLOW] = segs(start, end)


def split(
    store: FakeStore, start: int, end: int, *, member_source: str = VIDEO_SOURCE, role="video"
):
    """A collector C holding no segments, a video member and an audio member."""
    store.sources[SOURCE] = {
        "id": SOURCE,
        "source_collection": [{"id": VIDEO_SOURCE}, {"id": AUDIO_SOURCE}],
    }
    store.flows[FLOW] = {
        "id": FLOW,
        "source_id": SOURCE,
        "flow_collection": [{"id": AUDIO, "role": "audio"}, {"id": VIDEO, "role": role}],
    }
    store.flows[VIDEO] = {"id": VIDEO, "source_id": member_source, "segments_updated": iso_ago(5)}
    store.flows[AUDIO] = {"id": AUDIO, "source_id": AUDIO_SOURCE}
    store.listed[SOURCE] = [FLOW]
    store.segments[VIDEO] = segs(start, end)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", API)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "session-token")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("TAMS_PREVIEW_WINDOW_SECONDS", str(W))
    import boto3
    import source_reads
    import tams_store

    from shared_utilities import service_urls

    def no_aws(*args, **kwargs):  # nothing the preview does may reach AWS directly
        raise AssertionError(f"unexpected AWS client {args}")

    monkeypatch.setattr(boto3, "client", no_aws)
    monkeypatch.setattr(boto3, "resource", no_aws)
    service_urls.reset_cache()
    tams_store.clear_caches()
    _clear_windows()
    api = FakeApi()
    monkeypatch.setattr(source_reads, "transport", api)
    secrets = MagicMock()
    secrets.get_secret_value.return_value = {
        "SecretString": json.dumps(
            {
                "endpoint": "https://store.example/Prod/",
                "tokenUrl": "https://auth.example/oauth2/token",
                "clientId": "cid",
                "clientSecret": "csecret",
                "scopes": ["tams-api/read"],
            }
        )
    }
    monkeypatch.setattr(tams_store, "secrets_client_factory", lambda: secrets)
    holder: dict[str, FakeStore] = {}
    template = FakeStore(None)

    def factory(config):
        template.config = config
        holder["store"] = template
        return template

    monkeypatch.setattr(tams_store, "client_factory", factory)
    yield api, template, secrets
    tams_store.clear_caches()
    _clear_windows()
    service_urls.reset_cache()


def _event(path, query=None, permissions=PERMS, tenant=TENANT):
    claims = {"custom:tenant_id": tenant, "sub": "user-1"}
    if permissions is not None:
        claims["permissions"] = permissions
    headers = {"Authorization": "Bearer viewer"}
    return {
        "httpMethod": "GET",
        "path": path,
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "test-req-id",
            "path": f"/v1{path}",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def get(path, query=None, **kw):
    import routes.tams_preview  # noqa: F401 — registers the routes
    from handler import handler

    response = handler(_event(path, query, **kw), MagicMock())
    headers = {k.lower(): v for k, v in (response.get("headers") or {}).items()}
    for k, v in (response.get("multiValueHeaders") or {}).items():
        headers.setdefault(k.lower(), v[0] if isinstance(v, list) else v)
    body = response.get("body") or ""
    return response["statusCode"], headers, json.loads(body) if body else None


def _clear_windows():
    import routes.tams_preview

    routes.tams_preview.clear_caches()


def clear_pages_only():
    import tams_store

    tams_store._open_pages.clear()
    tams_store._closed_pages.clear()


def clear_pages():
    import tams_store

    tams_store._open_pages.clear()
    tams_store._closed_pages.clear()
    _clear_windows()


def window(**kw):
    status, headers, body = get(f"{BASE}/window", **kw)
    assert status == 200, body
    assert headers["cache-control"] == "private, no-store"
    return body


def ts(seconds: int) -> str:
    return f"{seconds}:0"


# ---------------------------------------------------------------- authorization


class TestAuthorization:
    def test_without_connectors_create_the_handler_answers_403(self, env):
        _, store, _ = env
        muxed(store, now_media() - 600, now_media(), updated_ago=5)
        for path in (f"{BASE}/window", f"/media/tams/preview/{INTEGRATION}/sources"):
            status, _, body = get(path, permissions="connectors:update")
            assert status == 403, body
        assert store.calls == []

    def test_an_admin_wildcard_may_preview(self, env):
        _, store, _ = env
        muxed(store, now_media() - 600, now_media(), updated_ago=5)
        assert get(f"{BASE}/window", permissions="*:*")[0] == 200

    @pytest.mark.parametrize(
        "resolve",
        [
            (404, {"error": {"code": "INTEGRATION_NOT_FOUND", "message": "no"}}),
            (400, {"error": {"code": "INTEGRATION_NOT_ACTIVE", "message": "no"}}),
            (200, {"data": {"provider": "s3", "type": "storage_connector", "secretArn": "a"}}),
            (200, {"data": {"provider": "tams", "type": "api_key", "secretArn": "a"}}),
        ],
        ids=["another-tenant-or-absent", "inactive", "not-tams", "not-storage-connector"],
    )
    def test_an_unfit_integration_is_one_non_disclosing_404(self, env, resolve):
        api, store, secrets = env
        api.resolve[INTEGRATION] = resolve
        status, headers, body = get(f"{BASE}/window")
        assert status == 404
        assert body["error"]["code"] == "PREVIEW_INTEGRATION_UNAVAILABLE"
        assert headers["cache-control"] == "private, no-store"
        secrets.get_secret_value.assert_not_called()

    def test_an_integration_of_another_tenant_is_not_found(self, env):
        # The resolve looks the id up in the request's tenant only (FakeApi answers 404
        # for any id it does not hold), and the call names the request's own tenant.
        api, _, _ = env
        status, _, body = get(f"/media/tams/preview/{OTHER_INTEGRATION}/{SOURCE}/window")
        assert status == 404
        assert body["error"]["code"] == "PREVIEW_INTEGRATION_UNAVAILABLE"
        (call,) = api.calls
        assert {k.lower(): v for k, v in call["headers"].items()}["x-tenant-id"] == TENANT

    def test_a_malformed_integration_id_is_404_without_a_resolve(self, env):
        api, _, _ = env
        assert get(f"/media/tams/preview/not-a-uuid/{SOURCE}/window")[0] == 404
        assert api.calls == []

    def test_a_resolve_5xx_is_503_with_retry_after(self, env):
        api, _, _ = env
        api.resolve[INTEGRATION] = (502, {"error": {"code": "BAD_GATEWAY"}})
        status, headers, body = get(f"{BASE}/window")
        assert status == 503
        assert headers["retry-after"]
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"

    def test_an_unreadable_secret_is_503(self, env):
        _, _, secrets = env
        secrets.get_secret_value.side_effect = RuntimeError("arn:aws:kms:detail")
        status, headers, body = get(f"{BASE}/window")
        assert status == 503
        assert headers["retry-after"]
        assert "arn:aws" not in json.dumps(body)

    def test_a_store_401_is_503(self, env):
        _, store, _ = env

        def refuse(path, params=None):
            exc = _not_found()
            exc.upstream_status_code = 401
            raise exc

        store.get_page = refuse
        status, headers, _ = get(f"{BASE}/window")
        assert status == 503
        assert headers["retry-after"]

    def test_a_flow_of_another_source_reads_as_absent(self, env):
        _, store, _ = env
        muxed(store, now_media() - 600, now_media(), updated_ago=5)
        store.flows[FOREIGN] = {"id": FOREIGN, "source_id": ELSEWHERE}
        status, _, body = get(f"{BASE}/flows/{FOREIGN}")
        assert status == 404
        assert body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"

    def test_another_source_than_the_previewed_one_reads_as_absent(self, env):
        _, store, _ = env
        muxed(store, now_media() - 600, now_media(), updated_ago=5)
        assert get(f"{BASE}/sources/{VIDEO_SOURCE}")[0] == 404
        status, _, body = get(f"{BASE}/sources/{SOURCE}")
        assert (status, body["id"]) == (200, SOURCE)


class TestPerAssetSurfaceUnchanged:
    """The per-asset surface answers today's 503 for every unfit integration."""

    @pytest.mark.parametrize(
        "resolve",
        [
            (404, {"error": {"code": "INTEGRATION_NOT_FOUND", "message": "no"}}),
            (400, {"error": {"code": "INTEGRATION_NOT_ACTIVE", "message": "no"}}),
            (200, {"data": {"provider": "tams", "type": "api_key", "secretArn": "a"}}),
        ],
    )
    def test_an_unfit_integration_is_still_503(self, monkeypatch, resolve):
        from tests.media.api import test_tams_playback_route as playback

        monkeypatch.setenv("PLATFORM_API_BASE_URL", API)
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x" * 40)
        monkeypatch.setenv("AWS_SESSION_TOKEN", "t")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        import source_reads
        import tams_store

        from shared_utilities import service_urls

        service_urls.reset_cache()
        source_reads.viewer_cache.clear()
        tams_store.clear_caches()
        api = playback.FakeApi()
        api.resolve = resolve
        monkeypatch.setattr(source_reads, "transport", api)
        status, headers, body = playback.get(playback.FLOW_PATH)
        assert status == 503
        assert headers["retry-after"]
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"
        source_reads.viewer_cache.clear()
        tams_store.clear_caches()


# ---------------------------------------------------------------- the window


class TestWindowCache:
    def test_a_second_request_does_not_read_the_store_again(self, env):
        _, store, _ = env
        edge = now_media() - 5 * W
        muxed(store, edge - 3 * W, edge, updated_ago=5 * W)
        first = window()
        # Page caches are emptied so only the window cache can answer.
        import tams_store

        tams_store._open_pages.clear()
        tams_store._closed_pages.clear()
        reads = lambda: [c for c in store.calls if c[0].endswith("/segments")]  # noqa: E731
        before = len(reads())
        assert window() == first
        assert len(reads()) == before

    def test_a_live_window_is_remembered_for_the_short_time_only(self, env, monkeypatch):
        _, store, _ = env
        import routes.tams_preview as tp
        import tams_store

        clock = [1000.0]
        monkeypatch.setattr(
            tp,
            "_open_windows",
            tp.source_reads.WindowCache(
                ttl_seconds=tams_store.OPEN_TTL_SECONDS, max_entries=8, clock=lambda: clock[0]
            ),
        )
        edge = now_media() - 3
        muxed(store, edge - 3 * W, edge, updated_ago=5)
        first = window()
        store.segments[FLOW].append((edge, edge + SEG))
        clear_pages_only()
        assert window() == first  # inside the 2 s
        clock[0] += tams_store.OPEN_TTL_SECONDS + 0.1
        assert window()["timerange"] != first["timerange"]

    def test_another_source_or_integration_is_not_served_the_cached_window(self, env):
        _, store, _ = env
        edge = now_media() - 5 * W
        muxed(store, edge - 3 * W, edge, updated_ago=5 * W)
        window()
        other = f"/media/tams/preview/{INTEGRATION}/aedfa17e-0000-4000-8000-0000000000ff/window"
        assert get(other)[2]["timerange"] is None


class TestWindow:
    def test_a_live_source_plays_its_last_window_and_moves_with_the_edge(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 3 * W, edge, updated_ago=5)
        body = window()
        assert body["live"] is True
        assert body["timerange"] == f"[{ts(edge - W)}_{ts(edge)})"
        assert body["durationSeconds"] == W
        assert body["spanSeconds"] == 3 * W
        store.segments[FLOW].append((edge, edge + SEG))
        clear_pages()
        assert window()["timerange"] == f"[{ts(edge + SEG - W)}_{ts(edge + SEG)})"

    def test_a_stopped_50_minute_source_plays_whole(self, env):
        _, store, _ = env
        edge = now_media() - 5 * W
        muxed(store, edge - 3000, edge, updated_ago=5 * W)
        body = window()
        assert body["live"] is False
        assert body["timerange"] == f"[{ts(edge - 3000)}_{ts(edge)})"

    def test_a_stopped_3_hour_source_plays_its_last_window(self, env):
        _, store, _ = env
        edge = now_media() - 5 * W
        muxed(store, edge - 3 * W, edge, updated_ago=5 * W)
        body = window()
        assert body["live"] is False
        assert body["timerange"] == f"[{ts(edge - W)}_{ts(edge)})"

    @pytest.mark.parametrize(("lag", "live"), [(60, True), (2 * W, False)])
    def test_without_segments_updated_the_edge_decides_in_tai(self, env, lag, live):
        _, store, _ = env
        edge = now_media() - lag
        muxed(store, edge - 600, edge, updated_ago=None)
        store.flows[FLOW]["timerange"] = f"[{ts(edge - 600)}_{ts(edge)})"
        assert window()["live"] is live

    def test_a_muxed_root_with_its_own_segments_makes_no_member_or_source_read(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 600, edge, updated_ago=5)
        window()
        paths = [p for p, _ in store.calls]
        assert len(paths) <= 3
        assert not any(p.startswith("/sources") for p in paths)
        assert f"/flows/{VIDEO}" not in paths and f"/flows/{AUDIO}" not in paths

    def test_a_split_collector_takes_its_window_from_the_video_member(self, env):
        _, store, _ = env
        edge = now_media() - 3
        split(store, edge - 600, edge)
        body = window()
        assert body["live"] is True
        assert body["timerange"] == f"[{ts(edge - 600)}_{ts(edge)})"
        paths = [p for p, _ in store.calls]
        assert len(paths) <= 5
        assert paths.count(f"/sources/{SOURCE}") == 1
        assert paths.count(f"/flows/{VIDEO}") == 1
        assert f"/flows/{AUDIO}" not in paths
        assert not any(p == f"/flows/{FLOW}/segments" for p in paths)

    def test_a_split_collector_without_roles_uses_its_first_member(self, env):
        _, store, _ = env
        edge = now_media() - 3
        split(store, edge - 600, edge, role="")
        store.flows[FLOW]["flow_collection"] = [{"id": VIDEO}, {"id": AUDIO}]
        assert window()["timerange"] == f"[{ts(edge - 600)}_{ts(edge)})"

    def test_a_member_outside_the_source_gives_no_window(self, env):
        _, store, _ = env
        split(store, now_media() - 600, now_media(), member_source=ELSEWHERE)
        body = window()
        assert body["timerange"] is None
        assert [p for p, _ in store.calls].count(f"/flows/{VIDEO}") == 1

    def test_window_discovery_reads_two_single_segments_at_most(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 600, edge, updated_ago=5)
        window()
        calls = store.segment_calls()
        assert len(calls) == 2
        for _, params in calls:
            assert params["limit"] == "1"
            assert "page" not in params

    def test_no_segments_read_when_the_flow_carries_its_timerange(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 600, edge, updated_ago=5)
        store.flows[FLOW]["timerange"] = f"[{ts(edge - 600)}_{ts(edge)})"
        window()
        assert store.segment_calls() == []

    def test_a_source_with_no_media_has_no_window(self, env):
        _, store, _ = env
        store.sources[SOURCE] = {"id": SOURCE}
        store.flows[FLOW] = {"id": FLOW, "source_id": SOURCE}
        store.listed[SOURCE] = [FLOW]
        assert window()["timerange"] is None


# ---------------------------------------------------------------- the player's calls


class TestPlayerCalls:
    def test_every_segments_request_is_closed_inside_the_window_and_bounded(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 3 * W, edge, updated_ago=5)
        store.page_size = 300
        status, headers, body = get(
            f"{BASE}/flows/{FLOW}/segments", {"timerange": "_", "limit": "5000"}
        )
        assert status == 200, body
        assert headers["cache-control"] == "private, no-store"
        from domain.tams_scope import parse_timerange

        player_calls = [q for _, q in store.segment_calls() if q.get("limit") != "1"]
        assert player_calls
        for params in player_calls:
            span = parse_timerange(params["timerange"])
            assert span.start is not None and span.end is not None
            assert span.start >= (edge - W) * NS and span.end <= edge * NS
            assert int(params["limit"]) <= 300
        assert all(u["presigned"] for s in body for u in s["get_urls"])

    def test_a_page_token_is_reclipped_and_pages_are_capped(self, env):
        import routes.tams_playback as route

        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 3 * W, edge, updated_ago=5)
        original = store._segments

        def paged(fid, params):
            items, _ = original(fid, {**params, "limit": "1"})
            nxt = f"/flows/{fid}/segments?timerange=_&limit=9999&page=p{len(store.calls)}"
            return items, nxt

        store._segments = paged
        status, headers, _ = get(f"{BASE}/flows/{FLOW}/segments", {"timerange": "_"})
        assert status == 200
        player = [q for _, q in store.segment_calls() if "presigned" in q]
        # the hour's concurrent sub-ranges all paged, so it was read page after page
        assert len(player) <= route.SPLIT_PARTS + route.MAX_STORE_PAGES
        token = parse_qs(headers["link"][1:].split(">")[0].split("?", 1)[1])["page"][0]
        before = len(store.segment_calls())
        get(f"{BASE}/flows/{FLOW}/segments", {"page": token})
        from domain.tams_scope import parse_timerange

        for _, params in [c for c in store.segment_calls()[before:] if "presigned" in c[1]]:
            span = parse_timerange(params["timerange"])
            assert span.start >= (edge - W) * NS and span.end <= edge * NS
            assert int(params["limit"]) <= 300

    def test_a_request_outside_the_window_is_empty_without_a_store_call(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 3 * W, edge, updated_ago=5)
        window()
        before = len(store.segment_calls())
        status, _, body = get(
            f"{BASE}/flows/{FLOW}/segments", {"timerange": f"[0:0_{ts(edge - 2 * W)})"}
        )
        assert (status, body) == (200, [])
        assert len([c for c in store.segment_calls()[before:] if "presigned" in c[1]]) == 0

    def test_an_empty_member_answers_an_empty_list_without_a_segment_read(self, env):
        """Omakase asks for each member's window; a member whose own timerange is empty
        holds nothing to read."""
        _, store, _ = env
        edge = now_media() - 3
        split(store, edge - 3 * W, edge)
        store.flows[AUDIO]["timerange"] = "()"
        timerange = window()["timerange"]
        before = len(store.calls)
        status, _, body = get(f"{BASE}/flows/{AUDIO}/segments", {"timerange": timerange})
        assert (status, body) == (200, [])
        assert not any(p.endswith("/segments") for p, _ in store.calls[before:])

    def test_a_live_flow_without_status_is_told_it_is_ingesting(self, env):
        _, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 600, edge, updated_ago=5)
        status, headers, body = get(f"{BASE}/flows/{FLOW}", {"include_timerange": "true"})
        assert status == 200, body
        assert headers["cache-control"] == "private, max-age=10"  # no URL in a flow
        assert headers["vary"] == "Authorization"
        assert body["tags"] == {"flow_status": "ingesting"}

    def test_a_stopped_flow_still_tagged_ingesting_keeps_its_tag_and_is_clipped(self, env):
        _, store, _ = env
        edge = now_media() - 5 * W
        muxed(store, edge - 3 * W, edge, updated_ago=5 * W, tags={"flow_status": "ingesting"})
        status, _, body = get(f"{BASE}/flows/{FLOW}", {"include_timerange": "true"})
        assert status == 200, body
        assert body["tags"] == {"flow_status": "ingesting"}
        assert body["timerange"] == f"[{ts(edge - W)}_{ts(edge)})"
        status, _, flows = get(f"{BASE}/flows", {"source_id": SOURCE})
        assert status == 200
        assert [f["id"] for f in flows] == [FLOW]
        assert flows[0]["timerange"] == f"[{ts(edge - W)}_{ts(edge)})"


# ---------------------------------------------------------------- the Sources list


class TestSourcesList:
    PATH = f"/media/tams/preview/{INTEGRATION}/sources"

    def test_lists_the_stores_sources(self, env):
        _, store, _ = env
        store.sources = {SOURCE: {"id": SOURCE, "label": "Programme"}, "x": {"id": "not-a-uuid"}}
        status, headers, body = get(self.PATH, {"label": "Programme", "limit": "10"})
        assert status == 200, body
        assert headers["cache-control"] == "private, no-store"
        assert [s["id"] for s in body] == [SOURCE]
        assert store.calls[-1] == ("/sources", {"limit": "10", "label": "Programme"})

    @pytest.mark.parametrize("label", ["", "x" * 257, "bad\x07label"])
    def test_a_bad_label_is_400(self, env, label):
        status, _, body = get(self.PATH, {"label": label})
        assert status == 400
        assert body["error"]["code"] == "PREVIEW_LABEL_INVALID"

    @pytest.mark.parametrize("limit", ["0", "51", "x"])
    def test_a_bad_limit_is_400(self, env, limit):
        status, _, body = get(self.PATH, {"limit": limit})
        assert status == 400
        assert body["error"]["code"] == "PREVIEW_LIMIT_INVALID"

    @pytest.mark.parametrize(
        "target",
        ["!!!not-base64!!!", "/flows/x/segments?page=1", "/sources?limit=500"],
        ids=["unreadable", "another-path", "bad-limit"],
    )
    def test_a_bad_page_token_is_400(self, env, target):
        from domain.tams_scope import encode_page

        token = target if target.startswith("!") else encode_page(target)
        status, _, body = get(self.PATH, {"page": token})
        assert status == 400
        assert body["error"]["code"] == "PREVIEW_PAGE_INVALID"

    def test_a_tokens_extra_parameters_are_dropped(self, env):
        from domain.tams_scope import encode_page

        _, store, _ = env
        token = encode_page("/sources?page=abc&label=News&limit=20&format=urn:x&tag.secret=1")
        status, _, _ = get(self.PATH, {"page": token})
        assert status == 200
        assert store.calls[-1] == ("/sources", {"page": "abc", "label": "News", "limit": "20"})

    def test_the_next_page_is_an_opaque_link(self, env):
        _, store, _ = env
        store.source_pages = [([{"id": SOURCE}], "/sources?page=n1&limit=50&foo=bar")]
        status, headers, _ = get(self.PATH)
        assert status == 200
        link = headers["link"]
        token = parse_qs(link[1:].split(">")[0].split("?", 1)[1])["page"][0]
        from domain.tams_scope import decode_sources_page

        assert decode_sources_page(token) == {"page": "n1", "limit": "50"}


# ---------------------------------------------------------------- no side effects


class TestNoSideEffects:
    def test_only_the_resolve_is_called_and_nothing_logs_a_url_or_secret(self, env, capsys):
        api, store, _ = env
        edge = now_media() - 3
        muxed(store, edge - 600, edge, updated_ago=5)
        for path, query in (
            (f"{BASE}/window", None),
            (f"{BASE}/sources/{SOURCE}", None),
            (f"{BASE}/flows", {"source_id": SOURCE}),
            (f"{BASE}/flows/{FLOW}", None),
            (f"{BASE}/flows/{FLOW}/segments", {"timerange": "_"}),
            (f"/media/tams/preview/{INTEGRATION}/sources", None),
        ):
            assert get(path, query)[0] == 200
        # One resolve (the client is cached), no asset, connector or event call; the
        # fixture also refuses any direct AWS client.
        assert [c["url"] for c in api.calls] == [f"{API}/integrations/{INTEGRATION}/resolve"]
        out = capsys.readouterr()
        logs = out.out + out.err
        for needle in ("X-Amz-Signature", "csecret", "https://bucket", "store.example", "Bearer"):
            assert needle not in logs


# ------------------------------------------------- undescribed muxed flows (probe)

from pathlib import Path  # noqa: E402

TS_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "h264_2997_aac_stereo.mpegts"
).read_bytes()


def by_reference(store: FakeStore, start: int, end: int):
    """Another tool's recording: one muxed TS flow describing none of its media."""
    store.sources[SOURCE] = {"id": SOURCE, "label": "Recording"}
    store.flows[FLOW] = {
        "id": FLOW,
        "source_id": SOURCE,
        "format": "urn:x-nmos:format:multi",
        "container": "video/mp2t",
        "codec": None,
        "essence_parameters": None,
        "flow_collection": None,
        "label": "Recording",
        "segments_updated": iso_ago(7200),
    }
    store.listed[SOURCE] = [FLOW]
    store.segments[FLOW] = segs(start, end)


@pytest.fixture
def probed(env, monkeypatch):
    import routes.tams_preview as preview

    reads: list[str] = []
    answer = {"bytes": TS_FIXTURE}

    def fake_get(url):
        reads.append(url)
        return answer["bytes"]

    monkeypatch.setattr(preview, "probe_transport", fake_get)
    monkeypatch.setattr(
        preview, "_probes", preview.source_reads.WindowCache(ttl_seconds=300, max_entries=8)
    )
    return env[1], reads, answer, preview


class TestUndescribedMuxedFlow:
    def test_the_probe_describes_a_video_member_at_29_97_and_an_audio_member(self, probed):
        store, reads, _, preview = probed
        by_reference(store, 1000, 1000 + 3600)
        assert window()["unplayable"] is None
        status, _, flows = get(f"{BASE}/flows", {"source_id": SOURCE})
        assert status == 200
        root = flows[0]
        vid = preview.synthesized_id(FLOW, "video")
        aud = preview.synthesized_id(FLOW, "audio")
        assert root["flow_collection"] == [
            {"id": vid, "role": "video"},
            {"id": aud, "role": "audio"},
        ]
        status, _, video = get(f"{BASE}/flows/{vid}", {"include_timerange": "true"})
        assert status == 200
        assert video["format"] == "urn:x-nmos:format:video"
        assert video["codec"] == "video/h264"
        assert video["essence_parameters"]["frame_rate"] == {
            "numerator": 30000,
            "denominator": 1001,
        }
        assert video["tags"] == {"medialake.preview_synthesized": "true"}
        _, _, audio = get(f"{BASE}/flows/{aud}")
        assert audio["essence_parameters"] == {"sample_rate": 48000, "channels": 2}
        # A synthesized member has no segments of its own: the root's muxed ones play.
        assert get(f"{BASE}/flows/{vid}/segments", {"timerange": "_"})[2] == []
        assert get(f"{BASE}/flows/{FLOW}/segments", {"timerange": "_"})[2]
        # One bounded read of the first segment, through its presigned HTTPS URL, cached.
        assert reads == ["https://bucket/o1000?X-Amz-Signature=sig"]

    def test_unreadable_bytes_make_the_window_unplayable(self, probed):
        store, _, answer, preview = probed
        answer["bytes"] = b"\x47" + b"\x00" * 4000
        by_reference(store, 1000, 1000 + 3600)
        body = window()
        assert body["unplayable"]["code"] == "PREVIEW_MEDIA_UNDESCRIBED"
        _, _, flows = get(f"{BASE}/flows", {"source_id": SOURCE})
        assert not flows[0].get("flow_collection")
        status, _, _ = get(f"{BASE}/flows/{preview.synthesized_id(FLOW, 'video')}")
        assert status == 404

    def test_a_described_flow_is_left_untouched_and_never_probed(self, probed):
        store, reads, _, _ = probed
        muxed(store, now_media() - 600, now_media(), updated_ago=5)
        assert window()["unplayable"] is None
        _, _, flows = get(f"{BASE}/flows", {"source_id": SOURCE})
        assert flows[0]["flow_collection"] == [
            {"id": VIDEO, "role": "video"},
            {"id": AUDIO, "role": "audio"},
        ]
        store.flows[FLOW] = {**store.flows[FLOW], "format": "urn:x-nmos:format:video"}
        clear_pages()
        get(f"{BASE}/flows", {"source_id": SOURCE})
        assert reads == []
