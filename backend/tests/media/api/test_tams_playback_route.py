"""``GET /media/tams/{assetId}/flows/{flowId}[/segments]`` end to end, with fakes.

The assets, connectors and integrations APIs are faked at ``source_reads.transport``
(signing is real, with static fake credentials); Secrets Manager and the store client
are faked at ``tams_store``'s seams.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import pytest

NS = 1_000_000_000
T0 = 1_761_200_000
HOUR = 3600
API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
TENANT = "tenant-1"
ASSET = "asset-1"
TOKEN = "Bearer viewer-token"
SOURCE = "src-multi"
FLOW = "flow-main"
AUDIO = "flow-audio"
VIDEO = "flow-video"
FOREIGN = "flow-foreign"


def asset_detail(**overrides):
    detail = {
        "assetId": ASSET,
        "connectorId": "conn-1",
        "sourceRef": SOURCE,
        "mediaTimeline": {"start": str(T0 * NS), "end": None},
    }
    detail.update(overrides)
    return detail


class FakeApi:
    def __init__(self):
        self.asset = (200, {"data": asset_detail()})
        self.connector = (200, {"data": {"config": {"integrationId": "int-1"}}})
        self.resolve = (
            200,
            {
                "data": {
                    "provider": "tams",
                    "type": "storage_connector",
                    "secretArn": "arn:secret",
                    "versionStage": "AWSCURRENT",
                }
            },
        )
        self.calls: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers)})
        if method == "GET" and url.startswith(f"{API}/assets/"):
            status, payload = self.asset
        elif method == "GET" and url == f"{API}/connectors/conn-1":
            status, payload = self.connector
        elif method == "POST" and url == f"{API}/integrations/int-1/resolve":
            status, payload = self.resolve
        else:
            raise AssertionError(f"unexpected call {method} {url}")
        return status, json.dumps(payload).encode()


class FakeStore:
    """``get_page`` over a tiny store: one multi source collecting audio + video."""

    #: When set (by a test, on the class), every read of the flow itself fails with this status.
    flow_fails_with: int | None = None

    def __init__(self, config):
        self.config = config
        self.calls: list[tuple[str, dict]] = []
        self.flows = {
            FLOW: {
                "id": FLOW,
                "source_id": SOURCE,
                "timerange": f"[{T0 - HOUR}:0_",
                "tags": {"flow_status": "ingesting"},
                "flow_collection": [
                    {"id": AUDIO, "role": "audio"},
                    {"id": VIDEO, "role": "video"},
                    {"id": FOREIGN, "role": "other"},
                ],
            },
            AUDIO: {"id": AUDIO, "source_id": "src-audio"},
            VIDEO: {"id": VIDEO, "source_id": "src-video"},
            FOREIGN: {"id": FOREIGN, "source_id": "src-elsewhere"},
        }
        self.pages: list[tuple[list, str | None]] = []

    def get_page(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if self.flow_fails_with is not None and path == f"/flows/{FLOW}":
            from shared_utilities.http_exceptions import HttpClientError

            exc = HttpClientError("upstream")
            exc.upstream_status_code = self.flow_fails_with
            raise exc
        if path == f"/sources/{SOURCE}":
            return {
                "id": SOURCE,
                "source_collection": [{"id": "src-audio"}, {"id": "src-video"}],
            }, None
        if path == "/flows":
            return [
                {
                    "id": "flow-stopped",
                    "source_id": SOURCE,
                    "timerange": f"[{T0 - 2 * HOUR}:0_{T0 - HOUR}:0)",
                },
                self.flows[FLOW],
                {"id": "flow-stray", "source_id": "other"},
            ], None
        if path.startswith("/flows/") and path.endswith("/segments"):
            if not self.pages:
                return [], None
            return self.pages.pop(0)
        flow_id = path.removeprefix("/flows/")
        if flow_id in self.flows:
            return self.flows[flow_id], None
        from shared_utilities.http_exceptions import HttpClientError

        exc = HttpClientError("not found")
        exc.upstream_status_code = 404
        raise exc


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", API)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "session-token")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    import source_reads
    import tams_store

    from shared_utilities import service_urls

    service_urls.reset_cache()
    source_reads.viewer_cache.clear()
    tams_store.clear_caches()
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
                "scopes": ["tams-api/read", "tams-api/write"],
            }
        )
    }
    monkeypatch.setattr(tams_store, "secrets_client_factory", lambda: secrets)
    stores: list[FakeStore] = []

    def factory(config):
        store = FakeStore(config)
        stores.append(store)
        return store

    monkeypatch.setattr(tams_store, "client_factory", factory)
    yield api, stores, secrets
    source_reads.viewer_cache.clear()
    tams_store.clear_caches()
    service_urls.reset_cache()


def _event(path, query=None, authorization=TOKEN):
    headers = {"Authorization": authorization} if authorization else {}
    return {
        "httpMethod": "GET",
        "path": path,
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "user-1"}},
            "requestId": "test-req-id",
            "path": f"/v1{path}",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def get(path, query=None, **kw):
    import routes.tams_playback  # noqa: F401 — registers the routes
    from handler import handler

    response = handler(_event(path, query, **kw), MagicMock())
    headers = {k.lower(): v for k, v in (response.get("headers") or {}).items()}
    for k, v in (response.get("multiValueHeaders") or {}).items():
        headers.setdefault(k.lower(), v[0] if isinstance(v, list) else v)
    body = response.get("body") or ""
    return response["statusCode"], headers, json.loads(body) if body else None


FLOW_PATH = f"/media/tams/{ASSET}/flows/{FLOW}"


class TestFlow:
    def test_the_flow_is_narrowed_to_the_asset(self, env):
        status, headers, body = get(FLOW_PATH, {"include_timerange": "true"})
        assert status == 200, body
        # no URL in a flow description: the player's second read of it is the browser's
        assert headers["cache-control"] == "private, max-age=10"
        assert body["id"] == FLOW
        assert body["tags"] == {"flow_status": "ingesting"}
        assert body["timerange"] == f"[{T0}:0_"  # the store's earlier hour is cut off
        assert [m["id"] for m in body["flow_collection"]] == [AUDIO, VIDEO]

    def test_a_flow_description_varies_on_authorization(self, env):
        """The browser may keep it for 10 s; a second user on the same profile must not
        be handed the first user's copy."""
        status, headers, _ = get(FLOW_PATH, {"include_timerange": "true"})
        assert status == 200
        assert headers["cache-control"] == "private, max-age=10"
        assert headers["vary"] == "Authorization"

    def test_the_store_client_is_built_from_the_integration_secret(self, env):
        api, stores, secrets = env
        get(FLOW_PATH)
        (store,) = stores
        assert store.config.endpoint == "https://store.example/Prod"
        assert store.config.client_id == "cid"
        assert store.config.scope == "tams-api/read tams-api/write"
        secrets.get_secret_value.assert_called_once_with(
            SecretId="arn:secret", VersionStage="AWSCURRENT"
        )

    def test_platform_calls_are_signed_as_media_service_and_viewer_token_stays_home(self, env):
        api, _, _ = env
        get(FLOW_PATH)
        asset_call, *service_calls = api.calls
        assert asset_call["url"] == f"{API}/assets/{ASSET}?fields=core"
        assert asset_call["headers"]["Authorization"] == TOKEN
        assert [c["url"] for c in service_calls] == [
            f"{API}/connectors/conn-1",
            f"{API}/integrations/int-1/resolve",
        ]
        for call in service_calls:
            headers = {k.lower(): v for k, v in call["headers"].items()}
            assert headers["x-source-service"] == "media-service"
            assert headers["x-tenant-id"] == TENANT
            assert headers["authorization"].startswith("AWS4-HMAC-SHA256 ")

    def test_the_viewer_check_is_cached_per_token_and_refusals_are_not(self, env):
        api, _, _ = env
        get(FLOW_PATH)
        get(FLOW_PATH)
        assert sum(1 for c in api.calls if "/assets/" in c["url"]) == 1
        get(FLOW_PATH, authorization="Bearer someone-else")
        assert sum(1 for c in api.calls if "/assets/" in c["url"]) == 2

        import source_reads

        source_reads.viewer_cache.clear()
        api.asset = (403, {"error": {"code": "FORBIDDEN", "message": "no"}})
        assert get(FLOW_PATH)[0] == 403
        assert get(FLOW_PATH)[0] == 403
        assert sum(1 for c in api.calls if "/assets/" in c["url"]) == 4

    def test_the_client_is_reused_across_requests(self, env):
        api, stores, _ = env
        get(FLOW_PATH)
        get(FLOW_PATH)
        assert len(stores) == 1
        assert sum(1 for c in api.calls if "/resolve" in c["url"]) == 1

    def test_a_collected_member_flow_is_readable(self, env):
        status, _, body = get(f"/media/tams/{ASSET}/flows/{AUDIO}")
        assert status == 200
        assert body["id"] == AUDIO

    def test_a_flow_of_another_source_reads_as_absent(self, env):
        status, _, body = get(f"/media/tams/{ASSET}/flows/{FOREIGN}")
        assert status == 404
        assert body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"

    def test_an_unknown_flow_is_404(self, env):
        status, _, _ = get(f"/media/tams/{ASSET}/flows/nope")
        assert status == 404

    @pytest.mark.parametrize("status", [401, 403, 404])
    def test_viewer_refusals_pass_through(self, env, status):
        api, stores, _ = env
        api.asset = (status, {"error": {"code": "X", "message": "no"}})
        assert get(FLOW_PATH)[0] == status
        assert stores == []  # nothing reaches the store

    def test_no_token_is_401(self, env):
        assert get(FLOW_PATH, authorization=None)[0] == 401

    def test_an_asset_that_is_not_a_live_source_is_404(self, env):
        api, _, _ = env
        api.asset = (200, {"data": asset_detail(connectorId=None)})
        assert get(FLOW_PATH)[0] == 404

    def test_a_non_tams_integration_is_503(self, env):
        api, _, _ = env
        api.resolve = (200, {"data": {"provider": "s3", "secretArn": "arn:secret"}})
        status, headers, body = get(FLOW_PATH)
        assert status == 503
        assert headers["retry-after"]
        assert "csecret" not in json.dumps(body)

    def test_an_unreadable_secret_is_503_without_the_aws_detail(self, env):
        _, _, secrets = env
        from botocore.exceptions import ClientError

        secrets.get_secret_value.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "arn:aws:kms:secret-detail"}},
            "GetSecretValue",
        )
        status, headers, body = get(FLOW_PATH)
        assert status == 503
        assert headers["retry-after"]
        assert headers["cache-control"] == "private, no-store"
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"
        assert "arn:aws" not in json.dumps(body)

    def test_a_binary_secret_is_503(self, env):
        _, _, secrets = env
        secrets.get_secret_value.return_value = {"SecretBinary": b"x"}
        status, _, body = get(FLOW_PATH)
        assert status == 503
        assert body["error"]["message"] != "x"

    def test_a_gone_connector_is_404(self, env):
        api, _, _ = env
        api.connector = (404, {"error": {"code": "NOT_FOUND"}})
        assert get(FLOW_PATH)[0] == 404


class TestStoresThatOmitFields:
    """A store may leave a flow's timerange and status out (TAMS makes both optional);
    the player cannot play without a timerange and plays live only when ingesting."""

    def _bare(self, env):
        _, stores, _ = env
        get(FLOW_PATH)
        store = stores[0]
        store.flows[FLOW] = {"id": FLOW, "source_id": SOURCE, "tags": {}}
        original = store.get_page

        def page(path, params=None):
            if path == f"/flows/{FLOW}/segments" and params.get("limit") == "1":
                store.calls.append((path, dict(params)))
                first = params.get("reverse_order") != "true"
                start = T0 if first else T0 + 600
                return [{"object_id": "o", "timerange": f"[{start}:0_{start + 6}:0)"}], None
            return original(path, params)

        store.get_page = page
        clear_store_pages()
        return store

    def test_the_timerange_is_the_span_of_the_segments(self, env):
        self._bare(env)
        status, _, body = get(FLOW_PATH, {"include_timerange": "true"})
        assert status == 200, body
        assert body["timerange"] == f"[{T0}:0_{T0 + 606}:0)"
        assert body["tags"] == {"flow_status": "ingesting"}  # the asset is still growing

    def test_a_complete_asset_is_not_marked_ingesting(self, env):
        api, _, _ = env
        api.asset = (
            200,
            {
                "data": asset_detail(
                    mediaTimeline={"start": str(T0 * NS), "end": str((T0 + 600) * NS)}
                )
            },
        )
        self._bare(env)
        body = get(FLOW_PATH)[2]
        assert body["timerange"] == f"[{T0}:0_{T0 + 600}:0)"
        assert body["tags"] == {}

    def test_an_hour_on_air_is_marked_ingesting(self, env):
        """A cut on air has a range end but no timeline end: still growing."""
        api, _, _ = env
        api.asset = (
            200,
            {
                "data": asset_detail(
                    derivation={"range": {"start": str(T0 * NS), "end": str((T0 + HOUR) * NS)}},
                    mediaTimeline={"start": str(T0 * NS), "end": None},
                )
            },
        )
        self._bare(env)
        assert get(FLOW_PATH)[2]["tags"] == {"flow_status": "ingesting"}

    def test_a_store_status_is_kept(self, env):
        _, stores, _ = env
        get(FLOW_PATH)
        stores[0].flows[FLOW]["tags"] = {"flow_status": "closed"}
        clear_store_pages()
        assert get(FLOW_PATH)[2]["tags"] == {"flow_status": "closed"}


def clear_store_pages():
    """Drop cached store pages, keeping the client (the fake store) itself."""
    import tams_store

    tams_store._open_pages.clear()
    tams_store._closed_pages.clear()


class TestSource:
    def test_the_assets_own_source(self, env):
        status, headers, body = get(f"/media/tams/{ASSET}/sources/{SOURCE}")
        assert status == 200, body
        assert headers["cache-control"] == "private, no-store"
        assert body["id"] == SOURCE

    def test_another_source_reads_as_absent(self, env):
        assert get(f"/media/tams/{ASSET}/sources/src-audio")[0] == 404

    def test_flows_lead_with_the_one_covering_the_asset(self, env):
        _, stores, _ = env
        status, _, body = get(f"/media/tams/{ASSET}/flows", {"source_id": SOURCE})
        assert status == 200, body
        assert [f["id"] for f in body] == [FLOW, "flow-stopped"]  # the stray is dropped
        assert body[0]["timerange"] == f"[{T0}:0_"
        assert body[1]["timerange"] == "()"
        assert stores[0].calls[-1] == (
            "/flows",
            {"source_id": SOURCE, "include_timerange": "true"},
        )

    def test_a_list_without_timeranges_is_ordered_by_each_flows_own(self, env):
        _, stores, _ = env
        get(FLOW_PATH)
        store = stores[0]
        store.flows["flow-old"] = {
            "id": "flow-old",
            "source_id": SOURCE,
            "timerange": f"[{T0 - 2 * HOUR}:0_{T0 - HOUR}:0)",
        }
        listed = [{"id": "flow-old", "source_id": SOURCE}, {"id": FLOW, "source_id": SOURCE}]
        original = store.get_page

        def page(path, params=None):
            if path == "/flows":
                store.calls.append((path, dict(params or {})))
                return listed, None
            return original(path, params)

        store.get_page = page
        status, _, body = get(f"/media/tams/{ASSET}/flows", {"source_id": SOURCE})
        assert status == 200, body
        assert [f["id"] for f in body] == [FLOW, "flow-old"]
        assert body[0]["timerange"] == f"[{T0}:0_"

    def test_any_other_flow_filter_is_an_empty_list(self, env):
        _, stores, _ = env
        assert get(f"/media/tams/{ASSET}/flows", {"source_id": "other"})[2] == []
        assert get(f"/media/tams/{ASSET}/flows")[2] == []
        assert not any(path == "/flows" for store in stores for path, _ in store.calls)


SEGMENTS = f"{FLOW_PATH}/segments"


def seg(i):
    start = T0 + i * 6
    return {
        "object_id": f"o{i}",
        "timerange": f"[{start}:0_{start + 6}:0)",
        "get_urls": [
            {"url": f"s3://bucket/o{i}", "presigned": False},
            {"url": f"https://bucket/o{i}?X-Amz-Signature=s", "presigned": True},
        ],
    }


class TestSegments:
    def test_segments_are_read_within_the_asset_with_presigned_urls_only(self, env):
        _, stores, _ = env
        get(FLOW_PATH)  # build the store
        stores[0].pages = [([seg(0), seg(1)], None)]
        status, headers, body = get(SEGMENTS, {"timerange": f"[{T0 - HOUR}:0_", "limit": "300"})
        assert status == 200, body
        assert headers["cache-control"] == "private, no-store"
        assert [s["object_id"] for s in body] == ["o0", "o1"]
        assert all(u["presigned"] for s in body for u in s["get_urls"])
        path, params = stores[0].calls[-1]
        assert path == f"/flows/{FLOW}/segments"
        assert params == {"timerange": f"[{T0}:0_", "limit": "300", "presigned": "true"}

    def test_the_trace_gets_a_redacted_summary_not_the_presigned_body(self, env, monkeypatch):
        import handler as handler_module

        recorded: dict = {}
        monkeypatch.setattr(handler_module.tracer, "disabled", False)
        monkeypatch.setattr(
            handler_module.tracer,
            "put_metadata",
            lambda key, value, namespace=None: recorded.__setitem__(key, value),
        )
        _, stores, _ = env
        get(FLOW_PATH)
        signed = (
            "https://bucket.s3.amazonaws.com/o?X-Amz-Credential=AKIDEXAMPLE%2F20260101"
            "&X-Amz-Security-Token=tokSENTINEL&X-Amz-Signature=sigSENTINEL"
        )
        segments = [seg(i) for i in range(400)]
        for s in segments:
            s["get_urls"][1]["url"] = signed
        stores[0].pages = [(segments, None)]

        status, _, body = get(SEGMENTS, {"timerange": "_"})

        assert status == 200
        assert len(body) == 400
        response = recorded["handler_response"]
        text = json.dumps(response)
        for leak in ("SENTINEL", "AKIDEXAMPLE", "X-Amz-Signature", "bucket.s3"):
            assert leak not in text
        assert response["status_code"] == 200
        assert response["body"]["count"] == 400  # summarised by shape, not kept whole
        assert len(text.encode()) < 8192
        assert recorded["handler_request"]["http_method"] == "GET"

    def test_a_cut_clips_to_its_range(self, env):
        api, stores, _ = env
        api.asset = (
            200,
            {
                "data": asset_detail(
                    derivation={"range": {"start": str(T0 * NS), "end": str((T0 + HOUR) * NS)}}
                )
            },
        )
        get(FLOW_PATH)
        get(SEGMENTS, {"timerange": "_"})
        from domain.tams_scope import parse_timerange

        spans = sorted(
            (
                parse_timerange(q["timerange"])
                for p, q in stores[0].calls
                if p.endswith("/segments") and "presigned" in q
            ),
            key=lambda span: span.start,
        )
        # an hour is read as contiguous sub-ranges that cover exactly the cut
        assert spans[0].start == T0 * NS and spans[-1].end == (T0 + HOUR) * NS
        assert all(a.end == b.start for a, b in zip(spans, spans[1:], strict=False))

    def test_a_range_outside_the_asset_is_an_empty_list(self, env):
        _, stores, _ = env
        status, headers, body = get(SEGMENTS, {"timerange": f"[0:0_{T0 - HOUR}:0)"})
        assert (status, body) == (200, [])
        assert headers["cache-control"] == "private, no-store"
        assert not any(p.endswith("/segments") for p, _ in stores[0].calls)

    def test_a_live_poll_past_a_cuts_end_is_an_empty_list(self, env):
        """The player polls the live edge of an on-air hour and keeps going past its end
        until the asset completes; every poll after the end was a 416."""
        api, stores, _ = env
        api.asset = (
            200,
            {
                "data": asset_detail(
                    derivation={"range": {"start": str(T0 * NS), "end": str((T0 + HOUR) * NS)}},
                    mediaTimeline={"start": str(T0 * NS), "end": None},
                )
            },
        )
        status, _, body = get(
            SEGMENTS, {"timerange": f"[{T0 + HOUR + 3}:866999936_", "limit": "300"}
        )
        assert (status, body) == (200, [])
        assert not any(p.endswith("/segments") for p, _ in stores[0].calls)

    def test_store_pages_are_followed_then_linked(self, env):
        import routes.tams_playback as route

        _, stores, _ = env
        get(FLOW_PATH)

        def nxt(i):
            return (
                f"/flows/{FLOW}/segments?timerange=%5B{T0}%3A0_&limit=300&presigned=true&page=p{i}"
            )

        stores[0].pages = [([seg(i)], nxt(i)) for i in range(route.MAX_STORE_PAGES)]
        status, headers, body = get(SEGMENTS, {"timerange": f"[{T0}:0_"})
        assert status == 200
        assert [s["object_id"] for s in body] == [f"o{i}" for i in range(route.MAX_STORE_PAGES)]
        link = headers["link"]
        assert link.startswith(f"<{'/v1' + SEGMENTS}?page=")
        assert link.endswith('>; rel="next"')
        assert "link" in headers["access-control-expose-headers"].lower()
        token = parse_qs(link[1:].split(">")[0].split("?", 1)[1])["page"][0]

        stores[0].pages = [([seg(9)], None)]
        status, headers, body = get(SEGMENTS, {"page": token})
        assert status == 200
        assert [s["object_id"] for s in body] == ["o9"]
        assert "link" not in headers
        # the token named the store's last link, clipped to the asset again
        assert stores[0].calls[-1][1]["page"] == f"p{route.MAX_STORE_PAGES - 1}"

    def test_a_page_token_for_another_flow_is_refused(self, env):
        from domain.tams_scope import encode_page

        token = encode_page(f"/flows/{AUDIO}/segments?page=x")
        status, _, _ = get(SEGMENTS, {"page": token})
        assert status == 400

    def test_a_bad_limit_is_400(self, env):
        assert get(SEGMENTS, {"limit": "many"})[0] == 400

    def test_a_refused_store_credential_drops_the_client(self, env):
        from shared_utilities.tams import TamsAuthenticationError

        _, stores, _ = env
        get(FLOW_PATH)

        def refuse(path, params=None):
            raise TamsAuthenticationError("no")

        stores[0].get_page = refuse
        assert get(SEGMENTS, {"timerange": f"[{T0}:0_"})[0] == 503
        get(SEGMENTS, {"timerange": f"[{T0 + 6}:0_"})
        assert len(stores) == 2  # rebuilt from the secret


# --- concurrency: the shared caches, members read once, member flows in parallel ------------


def test_the_window_cache_is_safe_across_threads():
    import threading

    import source_reads

    cache = source_reads.WindowCache(ttl_seconds=60, max_entries=64)
    errors: list[BaseException] = []

    def churn(worker):
        try:
            for i in range(2000):
                key = (worker, i % 100)
                cache.put(key, i)
                cache.get(key)
                cache.get((worker, (i + 1) % 100))
        except BaseException as exc:  # noqa: BLE001 — collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=churn, args=(w,)) for w in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(cache._entries) <= 64


def test_parallel_keeps_input_order_and_raises_the_first_error_in_order():
    import time as clock

    import routes.tams_playback as route

    def slow(value, delay):
        def call():
            clock.sleep(delay)
            return value

        return call

    assert route._parallel([slow("a", 0.05), slow("b", 0), slow("c", 0.02)]) == ["a", "b", "c"]

    finished: list[str] = []

    def fail(name, delay):
        def call():
            clock.sleep(delay)
            finished.append(name)
            raise ValueError(name)

        return call

    with pytest.raises(ValueError, match="first"):
        route._parallel([fail("first", 0.05), fail("second", 0)])
    assert sorted(finished) == ["first", "second"]  # every call finished before the raise


def test_a_scope_reads_its_source_once_however_many_flows_it_checks():
    import routes.tams_playback as route

    class Counting(route.PlaybackScope):
        source_ref = SOURCE
        reads = 0

        def store_get(self, path, params=None, *, closed):
            Counting.reads += 1
            return {"id": SOURCE, "source_collection": [{"id": "src-audio"}]}, None

    scope = Counting()
    assert scope.members() == ["src-audio"]
    scope.members().append("tampered")  # a caller's copy, not the memo
    assert scope.members() == ["src-audio"]
    assert Counting.reads == 1


def test_member_flows_keep_their_order_when_checked_concurrently(env):
    import time as clock

    _, stores, _ = env
    get(FLOW_PATH)
    store = stores[0]
    original = store.get_page

    def page(path, params=None):
        if path == f"/flows/{AUDIO}":
            clock.sleep(0.05)  # the first member answers last
        return original(path, params)

    store.get_page = page
    clear_store_pages()
    status, _, body = get(FLOW_PATH)
    assert status == 200, body
    assert [m["id"] for m in body["flow_collection"]] == [AUDIO, VIDEO]  # FOREIGN refused


# --- long ranges read as concurrent sub-ranges ----------------------------------------------


def closed_cut(api, start=T0, end=T0 + HOUR):
    """A complete cut ``[start, end)`` (seconds): its range and its timeline both end."""
    api.asset = (
        200,
        {
            "data": asset_detail(
                derivation={"range": {"start": str(start * NS), "end": str(end * NS)}},
                mediaTimeline={"start": str(start * NS), "end": str(end * NS)},
            )
        },
    )


def ranged_store(store, *, length=6, page_size=300, url=None):
    """Segments of ``length`` s over ``[T0, T0 + HOUR)``, answered by ``timerange``."""
    from domain.tams_scope import parse_timerange

    original = store.get_page
    url = url or (lambda i: f"https://bucket/o{i}?X-Amz-Signature=s")

    def page(path, params=None):
        params = dict(params or {})
        if not path.endswith("/segments"):
            return original(path, params)
        store.calls.append((path, params))
        span = parse_timerange(params.get("timerange"))
        lo = span.start if span.start is not None else -(2**62)
        hi = span.end if span.end is not None else 2**62
        starts = [s for s in range(T0, T0 + HOUR, length) if (s + length) * NS > lo and s * NS < hi]
        offset = int(params.get("page") or 0)
        chunk = starts[offset : offset + page_size]
        items = [
            {
                "object_id": f"o{s}",
                "timerange": f"[{s}:0_{s + length}:0)",
                "get_urls": [{"url": url(s), "presigned": True}],
            }
            for s in chunk
        ]
        more = offset + page_size < len(starts)
        nxt = f"{path}?{urlencode({**params, 'page': str(offset + page_size)})}" if more else None
        return items, nxt

    store.get_page = page
    return store


def urlencode(params):
    from urllib.parse import urlencode as encode

    return encode(params)


def player_calls(store):
    return [q for p, q in store.calls if p.endswith("/segments") and "presigned" in q]


class TestSplitSegments:
    def test_an_hour_is_four_concurrent_reads_answered_once_in_order(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        ranged_store(stores[0])
        status, headers, body = get(SEGMENTS, {"timerange": "_", "limit": "300"})
        assert status == 200, body
        assert "link" not in headers
        assert [s["object_id"] for s in body] == [f"o{s}" for s in range(T0, T0 + HOUR, 6)]
        calls = player_calls(stores[0])
        assert len(calls) == 4
        assert all(q["limit"] == "300" and q["presigned"] == "true" for q in calls)

    def test_a_segment_across_a_boundary_is_answered_once(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        ranged_store(stores[0], length=7)  # 900 s boundaries fall inside 7 s segments
        status, _, body = get(SEGMENTS, {"timerange": "_"})
        assert status == 200
        ids = [s["object_id"] for s in body]
        assert ids == [f"o{s}" for s in range(T0, T0 + HOUR, 7)]
        assert len(ids) == len(set(ids))

    def test_a_sub_range_that_pages_falls_back_to_reading_page_after_page(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        ranged_store(stores[0], page_size=100)
        status, headers, body = get(SEGMENTS, {"timerange": "_"})
        assert status == 200
        # today's answer: four store pages of the whole range, then a Link
        assert [s["object_id"] for s in body] == [f"o{s}" for s in range(T0, T0 + 2400, 6)]
        assert headers["link"].endswith('>; rel="next"')
        whole = [q for q in player_calls(stores[0]) if q["timerange"] == f"[{T0}:0_{T0 + HOUR}:0)"]
        assert len(whole) == 4

    def test_a_flow_the_asset_may_not_play_is_absent_during_a_split(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        ranged_store(stores[0])
        status, _, body = get(f"/media/tams/{ASSET}/flows/{FOREIGN}/segments", {"timerange": "_"})
        assert status == 404
        assert body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"

    def test_a_cold_split_resolves_the_integration_and_reads_its_secret_once(self, env):
        import tams_store

        api, _, secrets = env
        closed_cut(api)
        get(FLOW_PATH)
        tams_store.clear_caches()  # a cold container: no integration id, no client
        before = len(api.calls)
        status, _, _ = get(SEGMENTS, {"timerange": "_"})
        assert status == 200
        urls = [c["url"] for c in api.calls[before:]]
        assert sum("/connectors/" in u for u in urls) == 1
        assert sum(u.endswith("/resolve") for u in urls) == 1
        assert secrets.get_secret_value.call_count == 2  # the first request's and this one

    @staticmethod
    def _declared(env, numerator, *, length=6):
        """A complete hour cut whose flow declares ``numerator``/1 s segments; the store
        holds ``length`` s segments."""
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        stores[0].flows[FLOW]["segment_duration"] = {"numerator": numerator, "denominator": 1}
        clear_store_pages()
        return ranged_store(stores[0], length=length)

    def test_six_second_segments_are_read_as_three_parts(self, env):
        store = self._declared(env, 6)
        status, headers, body = get(SEGMENTS, {"timerange": "_", "limit": "300"})
        assert status == 200, body
        assert "link" not in headers
        assert [s["object_id"] for s in body] == [f"o{s}" for s in range(T0, T0 + HOUR, 6)]
        assert len(player_calls(store)) == 3  # 600 segments x 1.25 = 750, three pages

    def test_a_declared_seven_seconds_over_six_second_segments_still_fits_its_pages(self, env):
        store = self._declared(env, 7, length=6)
        status, headers, body = get(SEGMENTS, {"timerange": "_"})
        assert status == 200, body
        assert "link" not in headers
        assert len(body) == HOUR // 6
        calls = player_calls(store)
        assert len(calls) == 3
        assert not any("page" in q for q in calls)  # no sub-range had to page

    def test_long_segments_are_one_read(self, env):
        store = self._declared(env, 30, length=30)
        status, _, body = get(SEGMENTS, {"timerange": "_"})
        assert status == 200, body
        assert len(body) == HOUR // 30
        (call,) = player_calls(store)
        assert call["timerange"] == f"[{T0}:0_{T0 + HOUR}:0)"

    def test_segments_too_short_for_four_pages_are_read_page_after_page(self, env):
        import routes.tams_playback as route

        store = self._declared(env, 1, length=1)
        status, headers, body = get(SEGMENTS, {"timerange": "_"})
        assert status == 200, body
        calls = player_calls(store)
        # no sub-range read: the whole range, page after page, then a Link
        assert all(q["timerange"] == f"[{T0}:0_{T0 + HOUR}:0)" for q in calls)
        assert len(calls) == route.MAX_STORE_PAGES
        assert len(body) == route.MAX_STORE_PAGES * 300
        assert headers["link"].endswith('>; rel="next"')

    def test_an_empty_flow_answers_an_empty_list_without_a_segment_read(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        stores[0].flows[FLOW]["timerange"] = "()"
        clear_store_pages()
        before = len(stores[0].calls)
        status, _, body = get(SEGMENTS, {"timerange": "_"})
        assert (status, body) == (200, [])
        assert not any(p.endswith("/segments") for p, _ in stores[0].calls[before:])

    def test_a_short_range_is_one_read(self, env):
        api, stores, _ = env
        closed_cut(api)
        get(FLOW_PATH)
        ranged_store(stores[0])
        status, _, body = get(SEGMENTS, {"timerange": f"[{T0}:0_{T0 + 600}:0)"})
        assert status == 200 and len(body) == 100
        assert len(player_calls(stores[0])) == 1

    def test_an_open_ended_or_reversed_range_is_not_split(self, env):
        _, stores, _ = env
        get(FLOW_PATH)
        ranged_store(stores[0])
        get(SEGMENTS, {"timerange": f"[{T0}:0_"})
        get(SEGMENTS, {"timerange": f"[{T0}:0_{T0 + HOUR}:0)", "reverse_order": "true"})
        # each read page after page over its whole range, never as sub-ranges
        ranges = {q["timerange"] for q in player_calls(stores[0])}
        assert ranges == {f"[{T0}:0_", f"[{T0}:0_{T0 + HOUR}:0)"}


# --- a closed list the browser may keep -------------------------------------------------------


class TestClosedSegmentsCaching:
    def _list(self, env, url, *, closed=True, end=T0 + 600):
        api, stores, _ = env
        if closed:
            closed_cut(api, end=end)
        get(FLOW_PATH)
        ranged_store(stores[0], url=url)
        return get(SEGMENTS, {"timerange": "_"})

    def test_urls_with_time_to_spare_give_a_bounded_max_age(self, env):
        import time as clock

        expires = int(clock.time()) + 7200
        status, headers, _ = self._list(
            env, lambda i: f"https://b/o{i}?Expires={expires}&Signature=s"
        )
        assert status == 200
        assert headers["cache-control"] == "private, max-age=300"
        assert headers["vary"] == "Authorization"

    def test_the_max_age_leaves_the_whole_range_playable(self, env):
        import time as clock

        expires = int(clock.time()) + 600 + 120  # a 600 s range, 120 s to spare
        _, headers, _ = self._list(env, lambda i: f"https://b/o{i}?Expires={expires}&Signature=s")
        age = int(headers["cache-control"].removeprefix("private, max-age="))
        assert 100 <= age <= 120

    def test_urls_about_to_expire_are_not_kept(self, env):
        import time as clock

        expires = int(clock.time()) + 600 + 10
        _, headers, _ = self._list(env, lambda i: f"https://b/o{i}?Expires={expires}&Signature=s")
        assert headers["cache-control"] == "private, no-store"

    def test_a_url_that_does_not_say_when_it_expires_is_not_kept(self, env):
        _, headers, _ = self._list(env, lambda i: f"https://b/o{i}?X-Amz-Signature=s")
        assert headers["cache-control"] == "private, no-store"

    def test_a_growing_asset_is_never_kept(self, env):
        import time as clock

        expires = int(clock.time()) + 7200
        _, headers, _ = self._list(
            env, lambda i: f"https://b/o{i}?Expires={expires}&Signature=s", closed=False
        )
        assert headers["cache-control"] == "private, no-store"

    def test_sigv4_expiry_is_read_from_its_date_and_lifetime(self):
        import routes.tams_playback as route

        url = "https://b/o?X-Amz-Date=20261113T223256Z&X-Amz-Expires=3600&X-Amz-Signature=s"
        assert route._url_expiry(url) == 1794609176 + 3600
        assert route._url_expiry("https://b/o?Expires=soon") is None


def test_a_viewer_check_is_kept_for_two_minutes():
    import source_reads

    assert source_reads.VIEWER_TTL_SECONDS == 120.0
    assert source_reads.viewer_cache._ttl == 120.0


# --- a store that cannot be reached answers 503 in time ------------------------------------


class TestStoreOutage:
    """A connector or secret outage answers a typed 503 with ``Retry-After`` well inside
    API Gateway's 29 s, instead of each concurrent read queueing for the build lock."""

    @staticmethod
    def _connector_down(api, monkeypatch):
        calls = {"connector": 0}
        original = api.__class__.__call__

        def call(self, method, url, headers, body, timeout):
            if url == f"{API}/connectors/conn-1":
                calls["connector"] += 1
                self.calls.append({"method": method, "url": url, "headers": dict(headers)})
                if self.connector is None:
                    raise TimeoutError("timed out")
            return original(self, method, url, headers, body, timeout)

        monkeypatch.setattr(api.__class__, "__call__", call)
        api.connector = None
        return calls

    def test_a_connector_outage_is_one_read_and_a_503_with_retry_after(self, env, monkeypatch):
        api, _, _ = env
        calls = self._connector_down(api, monkeypatch)
        # check and first read run concurrently and both need the integration id
        status, headers, body = get(SEGMENTS, {"timerange": f"[{T0}:0_{T0 + 600}:0)"})
        assert status == 503, body
        assert headers["retry-after"] == "5"
        assert headers["cache-control"] == "private, no-store"
        assert body["error"]["code"] == "UPSTREAM_UNAVAILABLE"
        assert calls["connector"] == 1  # the waiter answered the remembered failure

    def test_a_remembered_failure_expires_after_retry_after(self, env, monkeypatch):
        import source_reads
        import tams_store

        api, _, _ = env
        now = [1000.0]
        monkeypatch.setattr(
            tams_store,
            "_failures",
            source_reads.WindowCache(
                ttl_seconds=tams_store.FAILURE_TTL_SECONDS, max_entries=8, clock=lambda: now[0]
            ),
        )
        calls = self._connector_down(api, monkeypatch)
        assert get(FLOW_PATH)[0] == 503
        assert get(FLOW_PATH)[0] == 503
        assert calls["connector"] == 1  # within Retry-After: answered from the memo
        api.connector = (200, {"data": {"config": {"integrationId": "int-1"}}})
        now[0] += tams_store.FAILURE_TTL_SECONDS + 0.1
        status, _, body = get(FLOW_PATH)
        assert status == 200, body
        assert calls["connector"] == 2

    def test_a_build_waits_no_longer_than_its_budget(self, env, monkeypatch):
        import time as clock

        import tams_store

        monkeypatch.setattr(tams_store, "BUILD_BUDGET_SECONDS", 0.2)
        monkeypatch.setattr(tams_store, "SECRET_READ_SECONDS", 0.0)
        assert tams_store._build_lock.acquire(timeout=1)
        try:
            started = clock.monotonic()
            status, headers, body = get(FLOW_PATH)
            elapsed = clock.monotonic() - started
        finally:
            tams_store._build_lock.release()
        assert status == 503, body
        assert headers["retry-after"] == "5"
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"
        assert elapsed < 2
        # a spent budget is about that caller, not the store: nothing is remembered
        assert get(FLOW_PATH)[0] == 200

    def test_platform_call_timeouts_never_exceed_the_remaining_budget(self, env, monkeypatch):
        import tams_store

        api, _, _ = env
        monkeypatch.setattr(tams_store, "BUILD_BUDGET_SECONDS", 3.0)
        monkeypatch.setattr(tams_store, "SECRET_READ_SECONDS", 1.0)
        timeouts: dict[str, float] = {}
        original = api.__class__.__call__

        def call(self, method, url, headers, body, timeout):
            if "/connectors/" in url or url.endswith("/resolve"):
                timeouts[url.rsplit("/", 1)[-1]] = timeout
            return original(self, method, url, headers, body, timeout)

        monkeypatch.setattr(api.__class__, "__call__", call)
        assert get(FLOW_PATH)[0] == 200
        assert set(timeouts) == {"conn-1", "resolve"}
        assert all(0 < t <= 3.0 for t in timeouts.values())

    def test_the_secrets_client_is_bounded(self, monkeypatch):
        import boto3
        import tams_store

        captured: dict = {}

        def client(service, **kwargs):
            captured.update(service=service, **kwargs)
            return object()

        monkeypatch.setattr(tams_store, "secrets_client_factory", None)
        monkeypatch.setattr(boto3, "client", client)
        tams_store._secrets()
        config = captured["config"]
        assert captured["service"] == "secretsmanager"
        assert (config.connect_timeout, config.read_timeout) == (1, 2)
        assert config.retries == {"max_attempts": 2, "mode": "standard"}


class TestStoreReadDeadline:
    """A store (or its token endpoint) that times out answers 503 with ``Retry-After``
    within the request's budget, on every read path: the real :class:`TamsHttpClient`
    over the playback's deadline-bounded HTTP client, with the network faked at
    ``requests.Session.request``. The budgets are scaled down so the test runs in about
    a second; :meth:`test_the_production_budget_fits_api_gateway` checks the real ones."""

    BUDGET = 1.2
    ATTEMPT = 0.3
    CONNECT = 0.05
    #: An API Gateway host resolves to six addresses; urllib3 tries each one with the
    #: whole connect timeout.
    ADDRESSES = 6

    @pytest.fixture
    def network(self, env, monkeypatch):
        import threading
        import time as clock

        import requests
        import tams_store

        from shared_utilities.http_client import RetryPolicy

        monkeypatch.setattr(tams_store, "client_factory", tams_store._new_client)
        monkeypatch.setattr(tams_store, "REQUEST_BUDGET_SECONDS", self.BUDGET)
        monkeypatch.setattr(tams_store, "STORE_ATTEMPT_SECONDS", self.ATTEMPT)
        monkeypatch.setattr(tams_store, "STORE_CONNECT_SECONDS", self.CONNECT)
        monkeypatch.setattr(tams_store, "MIN_ATTEMPT_SECONDS", 0.05)
        monkeypatch.setattr(tams_store, "SECRET_READ_SECONDS", 0.0)
        monkeypatch.setattr(
            tams_store,
            "STORE_RETRY",
            RetryPolicy(
                max_attempts=2,
                base_delay_seconds=0.01,
                max_delay_seconds=0.02,
                min_remaining_ms_for_retry=int((self.ATTEMPT + 0.02) * 1000),
            ),
        )
        lock = threading.Lock()
        state = {"token_down": False, "blackholed": False, "attempts": []}

        def response(payload):
            out = requests.Response()
            out.status_code = 200
            out._content = json.dumps(payload).encode()
            out.encoding = "utf-8"
            out.headers["Content-Type"] = "application/json"
            return out

        def request(session, method, url, **kwargs):
            connect, read = kwargs["timeout"]
            with lock:
                state["attempts"].append((method, url.split("?")[0], connect, read))
            down = "/segments" in url or (state["token_down"] and "oauth2" in url)
            if down and state["blackholed"]:
                # the connection never opens: each address waits the connect timeout
                clock.sleep(connect * self.ADDRESSES)
                raise requests.ConnectTimeout("connect timed out")
            if down:
                clock.sleep(read)
                raise requests.Timeout("timed out")
            if "oauth2" in url:
                return response(
                    {"access_token": "store-token", "token_type": "Bearer", "expires_in": 3600}
                )
            if f"/flows/{FLOW}" in url:
                return response(FakeStore(None).flows[FLOW])
            if f"/sources/{SOURCE}" in url:
                return response({"id": SOURCE, "source_collection": []})
            raise AssertionError(f"unexpected store call {method} {url}")

        monkeypatch.setattr(requests.Session, "request", request)
        return state

    def _assert_bounded_503(self, state, query):
        import time as clock

        started = clock.monotonic()
        status, headers, body = get(SEGMENTS, query)
        elapsed = clock.monotonic() - started
        assert status == 503, body
        assert headers["retry-after"] == "5"
        assert headers["cache-control"] == "private, no-store"
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"
        # within the budget, plus at most one attempt that was already under way
        assert elapsed < self.BUDGET + self.ATTEMPT + 0.3, elapsed
        assert state["attempts"], body
        assert all(
            0 < connect <= self.CONNECT and 0 < read <= self.ATTEMPT
            for _, _, connect, read in state["attempts"]
        )
        per_url: dict[tuple[str, str], int] = {}
        for method, url, _, _ in state["attempts"]:
            per_url[(method, url)] = per_url.get((method, url), 0) + 1
        return per_url

    def test_a_split_read_whose_sub_ranges_time_out_answers_503(self, env, network):
        api, _, _ = env
        closed_cut(api)  # an hour, read as concurrent sub-ranges after the flow check
        per_url = self._assert_bounded_503(network, {"timerange": "_"})
        segment_attempts = sum(n for (m, u), n in per_url.items() if u.endswith("/segments"))
        assert 1 <= segment_attempts <= 4 * 2  # four sub-ranges, two attempts each at most

    def test_a_page_after_page_read_that_times_out_answers_503(self, env, network):
        # a short live range: the flow check beside one read, then page after page
        per_url = self._assert_bounded_503(network, {"timerange": f"[{T0}:0_{T0 + 60}:0)"})
        assert all(n <= 2 for n in per_url.values())

    def test_a_token_endpoint_that_times_out_answers_503(self, env, network):
        network["token_down"] = True
        per_url = self._assert_bounded_503(network, {"timerange": f"[{T0}:0_{T0 + 60}:0)"})
        assert not any(u.endswith("/segments") for _, u in per_url)  # no token, no read

    def test_a_black_holed_token_endpoint_with_many_addresses_answers_503(self, env, network):
        # Live on a test deployment: a token endpoint that drops connections, on a host with
        # several addresses, took 12 s per 6 s attempt (24.7 s in all) before each
        # attempt had its own connect timeout.
        network["token_down"] = network["blackholed"] = True
        per_url = self._assert_bounded_503(network, {"timerange": f"[{T0}:0_{T0 + 60}:0)"})
        assert not any(u.endswith("/segments") for _, u in per_url)  # no token, no read

    def test_a_black_holed_store_answers_503_within_the_budget(self, env, network):
        api, _, _ = env
        closed_cut(api)
        network["blackholed"] = True
        self._assert_bounded_503(network, {"timerange": "_"})

    def test_no_store_attempt_starts_once_the_deadline_is_spent(self, env, monkeypatch):
        import tams_store

        now = [100.0]
        monkeypatch.setattr(tams_store, "_clock", lambda: now[0])
        client = tams_store._StoreHttp("tams-api", "https://store.example/Prod")
        token = tams_store._read_deadline.set(now[0] + 0.1)
        try:
            with pytest.raises(tams_store.source_reads.UpstreamError) as raised:
                client.request("GET", "/flows/x")
        finally:
            tams_store._read_deadline.reset(token)
        assert raised.value.error.status == 503
        assert raised.value.error.retry_after == tams_store.FAILURE_TTL_SECONDS

    def test_the_production_budget_fits_api_gateway(self):
        import tams_store

        # the deadline, plus the longest call that may be under way when it is reached
        longest_call = max(
            tams_store.STORE_ATTEMPT_SECONDS,
            tams_store.PLATFORM_TIMEOUT_SECONDS,
            tams_store.SECRET_READ_SECONDS,
        )
        assert tams_store.REQUEST_BUDGET_SECONDS + longest_call < 29
        # one attempt's connect is bounded per address, well under the attempt
        assert tams_store.STORE_CONNECT_SECONDS * 6 <= tams_store.STORE_ATTEMPT_SECONDS
        assert tams_store.STORE_RETRY.max_attempts == 2
        assert tams_store.STORE_RETRY.min_remaining_ms_for_retry > (
            tams_store.STORE_ATTEMPT_SECONDS * 1000
        )


# --- a store 4xx is answered as a 4xx, not as an outage -------------------------------------


class TestStoreClientErrors:
    @pytest.mark.parametrize("upstream", [400, 422])
    def test_a_store_that_rejects_the_request_answers_400(self, env, monkeypatch, upstream):
        monkeypatch.setattr(FakeStore, "flow_fails_with", upstream)
        status, headers, body = get(FLOW_PATH)
        assert status == 400, body
        assert body["error"]["code"] == "PLAYBACK_REQUEST_INVALID"
        assert "retry-after" not in headers

    @pytest.mark.parametrize("upstream", [401, 403, 408, 429, 500, 502])
    def test_credentials_busy_and_server_failures_stay_503(self, env, monkeypatch, upstream):
        monkeypatch.setattr(FakeStore, "flow_fails_with", upstream)
        status, headers, body = get(FLOW_PATH)
        assert status == 503, body
        assert body["error"]["code"] == "PLAYBACK_SOURCE_UNAVAILABLE"
        assert headers["retry-after"]

    def test_a_missing_flow_stays_404(self, env, monkeypatch):
        monkeypatch.setattr(FakeStore, "flow_fails_with", 404)
        assert get(FLOW_PATH)[0] == 404
