from __future__ import annotations

import pytest
from box_api import BoxClient, EventDeduper, RateLimiter
from box_errors import (
    BoxBadRequest,
    BoxBlockedByPolicy,
    BoxDownloadNotReady,
    BoxGone,
    BoxNoAccess,
    BoxNotFound,
    BoxRangeNotSatisfiable,
    BoxRateLimited,
    BoxRedirectRefused,
    BoxServerError,
    BoxSignInLost,
)

from tests.fakes import FakeResponse as R

DL = "https://dl.boxcloud.com/d/1/abc/download"


def test_get_me_sends_bearer_and_parses(make_client):
    client, s = make_client(R(200, {"id": "1"}))
    assert client.get_me() == {"id": "1"}
    assert s.calls[0]["headers"]["Authorization"] == "Bearer tok-1"
    assert s.calls[0]["url"] == "https://api.box.com/2.0/users/me"
    assert s.calls[0]["allow_redirects"] is False


def test_get_folder_requests_path_collection(make_client):
    client, s = make_client(R(200, {"id": "5"}))
    client.get_folder("5")
    assert "path_collection" in s.calls[0]["params"]["fields"]


def test_get_file_fields(make_client):
    client, s = make_client(R(200, {"id": "9"}))
    client.get_file("9")
    fields = s.calls[0]["params"]["fields"].split(",")
    for f in (
        "size",
        "sha1",
        "file_version",
        "etag",
        "sequence_id",
        "name",
        "path_collection",
        "item_status",
        "modified_at",
        "description",
        "owned_by",
    ):
        assert f in fields


def test_folder_items_marker_pagination(make_client):
    client, s = make_client(
        R(200, {"entries": [{"id": "1"}, {"id": "2"}], "next_marker": "m1"}),
        R(200, {"entries": [{"id": "3"}], "next_marker": ""}),
    )
    assert [e["id"] for e in client.iter_folder_items("7")] == ["1", "2", "3"]
    first, second = (c["params"] for c in s.calls)
    assert first["usemarker"] == "true" and first["limit"] == 1000 and "marker" not in first
    assert "fields" in first
    assert second["marker"] == "m1"


def test_429_honours_retry_after_then_succeeds(make_client, env):
    client, _ = make_client(
        R(429, {"code": "rate_limit_exceeded"}, {"Retry-After": "7"}), R(200, {})
    )
    client.get_me()
    assert env.sleeps == [7.5]  # Retry-After + jitter (rng 0.5)


def test_429_without_header_backs_off_and_is_bounded(make_client, env):
    client, s = make_client(*[R(429)] * 3, max_retries=2)
    with pytest.raises(BoxRateLimited):
        client.get_me()
    assert len(s.calls) == 3 and len(env.sleeps) == 2
    assert env.sleeps[1] > env.sleeps[0]


def test_429_with_huge_retry_after_raises_without_sleeping(make_client, env):
    client, _ = make_client(R(429, None, {"Retry-After": "9999"}))
    with pytest.raises(BoxRateLimited) as ei:
        client.get_me()
    assert ei.value.retry_after == 9999 and env.sleeps == []


def test_5xx_retried_then_succeeds(make_client, env):
    client, s = make_client(R(503), R(500), R(200, {"id": "1"}))
    assert client.get_me() == {"id": "1"}
    assert len(s.calls) == 3 and len(env.sleeps) == 2


def test_5xx_bounded(make_client):
    client, s = make_client(*[R(502)] * 3, max_retries=2)
    with pytest.raises(BoxServerError):
        client.get_me()
    assert len(s.calls) == 3


def test_network_error_retried(make_client):
    client, s = make_client(ConnectionError("boom"), R(200, {"id": "1"}))
    assert client.get_me() == {"id": "1"}
    assert len(s.calls) == 2


@pytest.mark.parametrize(
    ("status", "code", "exc"),
    [
        (404, "not_found", BoxNotFound),
        (403, "access_denied_insufficient_permissions", BoxNoAccess),
        (403, "forbidden_by_policy", BoxBlockedByPolicy),
        (410, None, BoxGone),
    ],
)
def test_typed_errors(make_client, status, code, exc):
    client, s = make_client(R(status, {"code": code, "request_id": "r1", "message": "m"}))
    with pytest.raises(exc) as ei:
        client.get_file("1")
    assert ei.value.status == status and ei.value.request_id == "r1"
    assert len(s.calls) == 1  # not retried


def test_blocked_by_policy_is_a_no_access(make_client):
    client, _ = make_client(R(403, {"code": "forbidden_by_policy"}))
    with pytest.raises(BoxNoAccess):
        client.get_me()


def test_401_refreshes_once_and_retries_with_new_token(make_client, env):
    client, s = make_client(R(401), R(200, {"id": "1"}))
    assert client.get_me() == {"id": "1"}
    assert env.refreshes == 1
    assert [c["headers"]["Authorization"] for c in s.calls] == ["Bearer tok-1", "Bearer tok-2"]


def test_second_401_is_sign_in_lost(make_client, env):
    client, s = make_client(R(401), R(401))
    with pytest.raises(BoxSignInLost):
        client.get_me()
    assert env.refreshes == 1 and len(s.calls) == 2


def test_each_call_gets_its_own_refresh(make_client, env):
    client, _ = make_client(R(401), R(200, {}), R(401), R(200, {}))
    client.get_me()
    client.get_me()
    assert env.refreshes == 2


def test_limiter_blocks_until_window_frees():
    now = [0.0]
    sleeps: list[float] = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    lim = RateLimiter(2, clock=lambda: now[0], sleep=sleep)
    lim.acquire()
    lim.acquire()
    lim.acquire()  # third must wait for the first to leave the 60 s window
    assert sum(sleeps) == pytest.approx(60.0, abs=0.01)


def test_client_default_rate_is_600(make_client):
    client, _ = make_client()
    assert client._limiter._cap == 600


# ---------------------------------------------------------------- events


def test_events_now_and_position(make_client):
    client, s = make_client(
        R(200, {"entries": [], "chunk_size": 0, "next_stream_position": "1348790499820"})
    )
    page = client.get_events("now")
    assert s.calls[0]["params"]["stream_type"] == "changes"
    assert s.calls[0]["params"]["stream_position"] == "now"
    assert page.events == [] and page.next_stream_position == "1348790499820"


def test_poll_events_dedupes_by_event_id_across_pages(make_client):
    e1, e2, e3 = ({"event_id": f"e{i}"} for i in (1, 2, 3))
    client, s = make_client(
        R(200, {"entries": [e1, e2], "chunk_size": 2, "next_stream_position": 11}),
        R(200, {"entries": [e2, e3], "chunk_size": 2, "next_stream_position": 12}),
        R(200, {"entries": [], "chunk_size": 0, "next_stream_position": 12}),
    )
    dedupe = EventDeduper()
    events, pos = client.poll_events("10", dedupe)
    assert [e["event_id"] for e in events] == ["e1", "e2", "e3"]
    assert pos == "12"
    assert s.calls[1]["params"]["stream_position"] == "11"
    # a later poll that repeats e3 yields nothing new
    client2, _ = make_client(
        R(200, {"entries": [e3], "chunk_size": 1, "next_stream_position": 13}),
        R(200, {"entries": [], "chunk_size": 0, "next_stream_position": 13}),
    )
    events, _ = client2.poll_events(pos, dedupe)
    assert events == []


def test_deduper_is_bounded():
    d = EventDeduper(capacity=2)
    d.fresh([{"event_id": "a"}, {"event_id": "b"}, {"event_id": "c"}])
    assert [e["event_id"] for e in d.fresh([{"event_id": "a"}])] == ["a"]  # evicted


# ---------------------------------------------------------------- webhooks


def test_no_webhook_is_asked_for_on_the_root_folder(make_client):
    client, s = make_client()
    with pytest.raises(BoxBadRequest):
        client.create_webhook("0", "https://example.test/hook", ["FILE.UPLOADED"])
    assert s.calls == []


def test_webhook_crud(make_client):
    client, s = make_client(
        R(201, {"id": "w1"}),
        R(200, {"id": "w1"}),
        R(200, {"id": "w1"}),
        R(204),
        R(200, {"entries": [{"id": "w1"}], "next_marker": "x"}),
        R(200, {"entries": [{"id": "w2"}]}),
    )
    client.create_webhook("5", "https://example.test/hook", ["FILE.UPLOADED"])
    client.get_webhook("w1")
    client.update_webhook("w1", address="https://example.test/new")
    assert client.delete_webhook("w1") is None
    assert [w["id"] for w in client.iter_webhooks()] == ["w1", "w2"]
    assert s.calls[0]["json"] == {
        "target": {"id": "5", "type": "folder"},
        "address": "https://example.test/hook",
        "triggers": ["FILE.UPLOADED"],
    }
    assert [c["method"] for c in s.calls[:4]] == ["POST", "GET", "PUT", "DELETE"]
    assert s.calls[5]["params"]["marker"] == "x"


# ---------------------------------------------------------------- downloads


def test_download_follows_allowed_redirect_without_authorization(make_client):
    client, s = make_client(R(302, None, {"Location": DL}), R(200, None, {}, [b"abc"]))
    resp = client.download("9", version_id="77")
    assert resp.status_code == 200
    api, dl = s.calls
    assert api["headers"]["Authorization"] == "Bearer tok-1"
    assert api["params"] == {"version": "77"}
    assert dl["url"] == DL
    assert not any(k.lower() == "authorization" for k in dl["headers"])
    assert dl["params"] is None


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example.com/x",
        "http://dl.boxcloud.com/d/1/abc",
        "https://boxcloud.com.evil.example/x",
        "https://evilboxcloud.com/x",
        "https://user:pw@dl.boxcloud.com/x",
        "https://dl.boxcloud.com:8443/x",
        "https://boxcloud.com/x",
    ],
)
def test_download_refuses_redirects_off_allowlist(make_client, location):
    client, s = make_client(R(302, None, {"Location": location}))
    with pytest.raises(BoxRedirectRefused) as ei:
        client.download("9")
    assert len(s.calls) == 1  # the second host was never contacted
    assert location not in str(ei.value)


def test_download_redirect_loop_is_bounded(make_client):
    client, _ = make_client(*[R(302, None, {"Location": DL})] * 5, max_redirects=2)
    with pytest.raises(BoxRedirectRefused):
        client.download("9")


def test_download_202_waits_retry_after_then_succeeds(make_client, env):
    client, s = make_client(
        R(202, None, {"Retry-After": "3"}), R(302, None, {"Location": DL}), R(200)
    )
    client.download("9")
    assert env.sleeps == [3.0] and len(s.calls) == 3
    assert s.calls[1]["headers"]["Authorization"].startswith("Bearer ")  # re-asked with auth


def test_download_202_bounded(make_client):
    client, _ = make_client(*[R(202, None, {"Retry-After": "1"})] * 3, max_not_ready=2)
    with pytest.raises(BoxDownloadNotReady):
        client.download("9")


def test_download_sends_range_to_both_hops(make_client):
    client, s = make_client(R(302, None, {"Location": DL}), R(206))
    client.download("9", byte_range=(100, 199))
    assert [c["headers"]["Range"] for c in s.calls] == ["bytes=100-199"] * 2


def test_download_416(make_client):
    client, _ = make_client(R(302, None, {"Location": DL}), R(416))
    with pytest.raises(BoxRangeNotSatisfiable):
        client.download("9", byte_range=(10**9, 10**9 + 1))


def test_download_expired_link_refresh_not_attempted_on_redirect_host(make_client, env):
    """A 401 from the download host is an error, not a token refresh."""
    client, _ = make_client(R(302, None, {"Location": DL}), R(401))
    with pytest.raises(BoxBadRequest):
        client.download("9")
    assert env.refreshes == 0


def test_client_constructs_default_session():
    assert BoxClient(lambda: "t", lambda: None)._session is not None
