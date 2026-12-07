"""POST /assets/<asset_id>/playback-link — player links for assistants (the get_playback tool)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest
from domain.playback_link import build_playback_link, readiness


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    monkeypatch.setenv("UI_URL", "https://media.example.test/")


# --- pure --------------------------------------------------------------------------


def test_readiness():
    proxy = {"purposes": ["proxy/viewing"], "status": "active"}
    assert readiness([{"purposes": ["source/original"]}, proxy]) == "ready"
    assert readiness([{"purposes": ["proxy/viewing"], "status": "processing"}]) == "not_ready"
    assert (
        readiness([{"purposes": ["source/original"]}, {"purposes": ["still/thumbnail"]}])
        == "unavailable"
    )
    assert readiness([]) == "unavailable"


def _link(**kw):
    base = {
        "ui_url": "https://media.example.test",
        "asset_id": "a1",
        "start_ms": None,
        "end_ms": None,
        "duration_seconds": 120.0,
        "status": "ready",
    }
    return build_playback_link(**{**base, **kw})


def test_link_shape_and_units():
    link = _link(start_ms=18400, end_ms=32750)
    assert link["playerUrl"] == "https://media.example.test/assets/a1?t=18.4&te=32.75"
    assert link["clipEnforced"] is False and link["durationMs"] == 120000
    assert link["status"] == "ready" and "has not started" in link["note"]
    assert _link()["playerUrl"] == "https://media.example.test/assets/a1"
    assert _link(start_ms=0)["playerUrl"].endswith("?t=0")
    assert _link(end_ms=5000)["playerUrl"] == "https://media.example.test/assets/a1"  # te needs t


@pytest.mark.parametrize(
    "kw",
    [
        {"start_ms": 5000, "end_ms": 5000},
        {"start_ms": 5000, "end_ms": 1000},
        {"start_ms": 121_500},  # > duration + 1 s tolerance
        {"start_ms": 0, "end_ms": 200_000},
    ],
)
def test_out_of_range_times_are_refused(kw):
    with pytest.raises(ValueError, match="INVALID_TIME_RANGE"):
        _link(**kw)


def test_end_may_overshoot_within_tolerance_and_unknown_duration_is_not_checked():
    assert _link(start_ms=119_000, end_ms=120_900)["endMs"] == 120_900
    assert _link(start_ms=10**9, duration_seconds=None)["startMs"] == 10**9


def test_the_link_alone_carries_no_media_url():
    link = _link(start_ms=1000, end_ms=2000)
    for v in link.values():
        assert not (isinstance(v, str) and ("s3://" in v or "X-Amz" in v or "/media/" in v))


# --- route -------------------------------------------------------------------------


def _event(asset_id: str, body: dict | None) -> dict:
    return {
        "httpMethod": "POST",
        "path": f"/assets/{asset_id}/playback-link",
        "headers": {"content-type": "application/json"},
        "pathParameters": {"asset_id": asset_id},
        "queryStringParameters": None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


class TestRoute:
    @patch("api.routes.playback_link._repository")
    def test_builds_a_link_from_the_assets_own_duration(self, repo, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = {
            "asset_id": "a1",
            "metadata": {"technical.general": {"durationSeconds": 60}},
        }
        repo.list_representations.return_value = [
            {"purposes": ["proxy/viewing"], "status": "active"}
        ]
        r = handler(_event("a1", {"startMs": 1500, "endMs": 4000}), lambda_context)
        assert r["statusCode"] == 200
        data = json.loads(r["body"])["data"]
        assert data["playerUrl"] == "https://media.example.test/assets/a1?t=1.5&te=4"
        assert data["status"] == "ready" and data["durationMs"] == 60000
        repo.find_meta_core.assert_called_once_with("tenant-1", "a1")

    @patch("api.routes.playback_link._repository")
    def test_missing_asset_is_404_and_bad_range_is_400(self, repo, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = None
        assert handler(_event("nope", None), lambda_context)["statusCode"] == 404
        repo.find_meta_core.return_value = {
            "asset_id": "a1",
            "metadata": {"technical.general": {"durationSeconds": 10}},
        }
        repo.list_representations.return_value = []
        r = handler(_event("a1", {"startMs": 50_000}), lambda_context)
        assert r["statusCode"] == 400
        # The project envelope: the Gateway interceptor forwards error.message on a 400.
        assert "INVALID_TIME_RANGE" in json.loads(r["body"])["error"]["message"]

    @patch("api.routes.playback_link._repository")
    def test_no_body_means_the_plain_asset_link(self, repo, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = {"asset_id": "a1"}
        repo.list_representations.return_value = []
        data = json.loads(handler(_event("a1", None), lambda_context)["body"])["data"]
        assert (
            data["playerUrl"] == "https://media.example.test/assets/a1"
            and data["status"] == "unavailable"
        )


# --- the inline player embed (MCP Apps) --------------------------------------------

from domain.playback_embed import TTL_CAP_SECONDS, build_embed, embed_ttl_seconds  # noqa: E402

_REPS = [
    {"representation_id": "rep-src", "purposes": ["source/original"]},
    {"representation_id": "rep-proxy", "purposes": ["proxy/viewing"], "status": "active"},
    {"representation_id": "rep-thumb", "purposes": ["still/thumbnail"]},
    {"representation_id": "rep-strip", "purposes": ["still/filmstrip"]},
]
_LOCS = {
    "rep-src": [{"entity_type": "location", "uri": "s3://customer/raw.mov"}],
    "rep-proxy": [
        {
            "entity_type": "location",
            "origin": "managed",
            "uri": "s3://derived/tenant/t1/assets/a1/proxy.mp4",
        }
    ],
    "rep-thumb": [
        {
            "entity_type": "location",
            "origin": "managed",
            "uri": "s3://derived/tenant/t1/assets/a1/poster.jpg",
        }
    ],
}


def _signer(calls):
    def sign(url, exp):
        calls.append((url, exp))
        return f"{url}?Signature=x&Expires={exp}"

    return sign


def test_ttl_is_duration_plus_grace_within_bounds():
    assert embed_ttl_seconds(60) == 60 + 15 * 60
    assert embed_ttl_seconds(1) == 1 + 15 * 60  # never below the 15-minute grace
    assert embed_ttl_seconds(3600) == 3600 + 15 * 60
    assert embed_ttl_seconds(10 * 3600) == TTL_CAP_SECONDS == 4 * 3600
    assert embed_ttl_seconds(None) == TTL_CAP_SECONDS
    assert embed_ttl_seconds(0) == TTL_CAP_SECONDS


def test_embed_signs_exactly_the_proxy_and_poster_objects():
    calls = []
    e = build_embed(
        tenant_id="t1",
        representations=_REPS,
        subtree=lambda r: _LOCS.get(r, []),
        media_domain="m.example",
        duration_seconds=100,
        now_epoch=1000,
        sign=_signer(calls),
    )
    assert [u for u, _ in calls] == [
        "https://m.example/media/proxy/tenant/t1/assets/a1/proxy.mp4",
        "https://m.example/media/thumb/tenant/t1/assets/a1/poster.jpg",
    ]
    assert e["expiresAt"] == 1000 + 100 + 15 * 60 and all(exp == e["expiresAt"] for _, exp in calls)
    assert e["mimeType"] == "video/mp4" and "posterUrl" in e
    assert "raw.mov" not in str(e)  # never the original


@pytest.mark.parametrize(
    "reps,locs,why",
    [
        ([r for r in _REPS if r["representation_id"] != "rep-proxy"], _LOCS, "no proxy"),
        (
            _REPS,
            {**_LOCS, "rep-proxy": [{"entity_type": "location", "uri": "s3://customer/p.mp4"}]},
            "not managed",
        ),
        (
            _REPS,
            {
                **_LOCS,
                "rep-proxy": [
                    {
                        "entity_type": "location",
                        "origin": "managed",
                        "uri": "s3://d/tenant/OTHER/p.mp4",
                    }
                ],
            },
            "another tenant's key",
        ),
        (
            [
                {**r, "status": "processing"} if r["representation_id"] == "rep-proxy" else r
                for r in _REPS
            ],
            _LOCS,
            "proxy not ready",
        ),
    ],
)
def test_no_embed_when_the_proxy_is_not_a_managed_object_of_this_tenant(reps, locs, why):
    calls = []
    e = build_embed(
        tenant_id="t1",
        representations=reps,
        subtree=lambda r: locs.get(r, []),
        media_domain="m.example",
        duration_seconds=100,
        now_epoch=0,
        sign=_signer(calls),
    )
    assert e is None and calls == [], why


def _mcp_event(asset_id, body, family):
    e = _event(asset_id, body)
    if family is not None:
        e["headers"]["X-MCP-Client"] = family
    return e


class TestEmbedRoute:
    @patch("api.routes.playback_link.get_embed_signing")
    @patch("api.routes.playback_link._repository")
    def test_mcp_clients_get_an_embed_others_do_not(self, repo, signing, lambda_context):
        from api.handler import handler
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        from shared_utilities.cloudfront_signer import load_private_key

        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        signing.return_value = MagicMock(
            media_domain="m.example", key_pair_id="K1", private_key=load_private_key(pem)
        )
        repo.find_meta_core.return_value = {
            "asset_id": "a1",
            "metadata": {"technical.general": {"durationSeconds": 120}},
        }
        repo.list_representations.return_value = _REPS
        repo.get_representation_subtree.side_effect = lambda t, a, r: [
            {**loc, "uri": loc["uri"].replace("/t1/", "/tenant-1/")} for loc in _LOCS.get(r, [])
        ]

        r = handler(_mcp_event("a1", {"startMs": 1000}, "claude"), lambda_context)
        data = json.loads(r["body"])["data"]
        assert r["statusCode"] == 200
        embed = data["embed"]
        assert embed["videoUrl"].startswith("https://m.example/media/proxy/tenant/tenant-1/")
        assert "Signature=" in embed["videoUrl"] and "Key-Pair-Id=K1" in embed["videoUrl"]
        assert data["playerUrl"].startswith("https://media.example.test/assets/a1")

        for family in (None, ""):
            data = json.loads(handler(_mcp_event("a1", None, family), lambda_context)["body"])[
                "data"
            ]
            assert "embed" not in data, family

    @patch("api.routes.playback_link.get_embed_signing", return_value=None)
    @patch("api.routes.playback_link._repository")
    def test_no_media_plane_means_the_link_alone(self, repo, _signing, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = {"asset_id": "a1"}
        repo.list_representations.return_value = _REPS
        data = json.loads(handler(_mcp_event("a1", None, "claude"), lambda_context)["body"])["data"]
        assert "embed" not in data and data["status"] == "ready"


@pytest.mark.parametrize(
    "key",
    [
        "tenant/t1/assets/a1/*.mp4",  # a policy wildcard would sign every match
        "tenant/t1/assets/a1/p?.mp4",
        "tenant/t1/../t2/assets/a1/proxy.mp4",
        "tenant/t1/assets/a1/pro xy.mp4",
        "tenant/t1/assets/a1/proxy.mp4#frag",
        "tenant/t1/assets/a1/pr%2e.mp4",
    ],
)
def test_keys_a_policy_would_read_as_more_than_one_object_are_refused(key):
    locs = {
        **_LOCS,
        "rep-proxy": [{"entity_type": "location", "origin": "managed", "uri": f"s3://d/{key}"}],
    }
    calls = []
    e = build_embed(
        tenant_id="t1",
        representations=_REPS,
        subtree=lambda r: locs.get(r, []),
        media_domain="m.example",
        duration_seconds=10,
        now_epoch=0,
        sign=_signer(calls),
    )
    assert e is None and calls == []


def test_url_special_characters_in_a_valid_key_are_percent_encoded():
    locs = {
        **_LOCS,
        "rep-proxy": [
            {
                "entity_type": "location",
                "origin": "managed",
                "uri": "s3://d/tenant/t1/a/b:c+d=e.mp4",
            }
        ],
    }
    calls = []
    build_embed(
        tenant_id="t1",
        representations=_REPS,
        subtree=lambda r: locs.get(r, []),
        media_domain="m.example",
        duration_seconds=10,
        now_epoch=0,
        sign=_signer(calls),
    )
    assert calls[0][0] == "https://m.example/media/proxy/tenant/t1/a/b%3Ac%2Bd%3De.mp4"


class TestEmbedFailureKeepsTheLink:
    @pytest.mark.parametrize("boom", [RuntimeError("ssm throttled"), ValueError("bad PEM")])
    @patch("api.routes.playback_link.get_embed_signing")
    @patch("api.routes.playback_link._repository")
    def test_a_failing_embed_degrades_to_the_plain_link(self, repo, signing, boom, lambda_context):
        from api.handler import handler

        signing.side_effect = boom
        repo.find_meta_core.return_value = {"asset_id": "a1"}
        repo.list_representations.return_value = _REPS
        r = handler(_mcp_event("a1", None, "claude"), lambda_context)
        assert r["statusCode"] == 200
        data = json.loads(r["body"])["data"]
        assert "embed" not in data and data["playerUrl"].startswith(
            "https://media.example.test/assets/a1"
        )


def test_the_route_never_records_its_response_in_traces():
    import inspect

    from api.routes import playback_link as route

    src = inspect.getsource(route)
    assert "@tracer.capture_method(capture_response=False)" in src


# --- transcript beside the player ----------------------------------------------------

from domain.playback_embed import (  # noqa: E402
    TRANSCRIPT_MAX_CHARS,
    TRANSCRIPT_MAX_ROWS,
    transcript_lane,
    transcript_rows,
)


def test_transcript_lane_prefers_speaker_turns_and_needs_a_production_version():
    aliases = [
        {"namespace": "editorial.interviews", "production": 2},
        {"namespace": "audio.transcript", "production": 1},
        {"namespace": "audio.speaker-turns", "production": 3},
    ]
    assert transcript_lane(aliases) == ("audio.speaker-turns", 3)
    assert transcript_lane([{"namespace": "audio.speaker-turns", "production": None}]) is None
    assert transcript_lane([{"namespace": "editorial.interviews", "production": 2}]) is None


def test_transcript_rows_are_compact_ordered_and_bounded():
    rows = [
        {
            "start_ms": 5000,
            "end_ms": 6000,
            "payload": {"label": "  second   line ", "speaker": "SPEAKER_02"},
        },
        {"start_ms": 1000, "end_ms": 2000, "payload": {"text": "first"}},
        {"start_ms": 3000, "end_ms": 4000, "payload": {"label": ""}},  # skipped: no text
        {"start_ms": 7000, "end_ms": 8000, "payload": {"label": "x" * (TRANSCRIPT_MAX_CHARS + 50)}},
    ]
    out = transcript_rows(rows)
    assert [r["s"] for r in out] == [1000, 5000, 7000]
    assert out[1] == {"s": 5000, "e": 6000, "t": "second line", "sp": "SPEAKER_02"}
    assert len(out[2]["t"]) == TRANSCRIPT_MAX_CHARS and out[2]["t"].endswith("...")
    many = [
        {"start_ms": i, "end_ms": i + 1, "payload": {"label": "a"}}
        for i in range(TRANSCRIPT_MAX_ROWS + 10)
    ]
    assert len(transcript_rows(many)) == TRANSCRIPT_MAX_ROWS


class TestTranscriptInTheEmbed:
    def _signing(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        from shared_utilities.cloudfront_signer import load_private_key

        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        return MagicMock(
            media_domain="m.example", key_pair_id="K1", private_key=load_private_key(pem)
        )

    def _repo(self, repo):
        repo.find_meta_core.return_value = {"asset_id": "a1", "title": "Show"}
        repo.list_representations.return_value = _REPS
        repo.get_representation_subtree.side_effect = lambda t, a, r: [
            {**loc, "uri": loc["uri"].replace("/t1/", "/tenant-1/")} for loc in _LOCS.get(r, [])
        ]

    @staticmethod
    def _lanes(lanes, windows):
        """A 60 s-chunk speaker-turns lane from t=0 to 4 min, read window by window."""
        from types import SimpleNamespace

        lanes.list_lane_states.return_value = [
            {"namespace": "audio.speaker-turns", "latest": 2, "production_count": 2}
        ]
        lanes.get_state.return_value = SimpleNamespace(
            origin_ns=None, head_ms=4 * 60_000, chunk_ms=60_000, purged_at=None
        )
        lanes.read_range.side_effect = lambda t, a, ns, lo, hi: SimpleNamespace(
            rows=windows.get(lo, [])
        )

    @patch("api.routes.playback_link.get_embed_signing")
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_the_embed_carries_the_transcript_read_to_the_head(
        self, repo, lanes, signing, lambda_context
    ):
        from api.handler import handler

        signing.return_value = self._signing()
        self._repo(repo)
        self._lanes(
            lanes,
            {
                0: [
                    {"start_ms": 0, "end_ms": 1000, "payload": {"label": "hello", "speaker": "S1"}}
                ],
                # A window is read from the floor; nothing past 10 chunks was asked for.
            },
        )
        data = json.loads(handler(_mcp_event("a1", None, "claude"), lambda_context)["body"])["data"]
        assert data["title"] == "Show"
        assert data["embed"]["transcript"] == [{"s": 0, "e": 1000, "t": "hello", "sp": "S1"}]
        assert lanes.read_range.call_args_list[0].args[2:5] == ("audio.speaker-turns", 0, 240_000)

    @patch("api.routes.playback_link.get_embed_signing")
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_failing_transcript_keeps_the_video(self, repo, lanes, signing, lambda_context):
        from api.handler import handler

        signing.return_value = self._signing()
        self._repo(repo)
        self._lanes(lanes, {})
        lanes.read_range.side_effect = RuntimeError("throttled")
        data = json.loads(handler(_mcp_event("a1", None, "claude"), lambda_context)["body"])["data"]
        assert "videoUrl" in data["embed"] and "transcript" not in data["embed"]
