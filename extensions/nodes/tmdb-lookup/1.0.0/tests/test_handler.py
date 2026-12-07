"""Unit tests for the tmdb-lookup node handler (1.1.1).

The node runs against the REAL middleware credential store and third-party client
(``ctx.credentials`` / ``ctx.external_http``); only Secrets Manager and the socket are
faked. So these tests check what actually goes on the wire: a v4 Read Access Token
travels as ``Authorization: Bearer`` and a v3 API Key as the ``api_key`` parameter,
both to ``api.themoviedb.org`` and nowhere else, never in the output.
"""

from __future__ import annotations

import json
import logging
import pathlib
import urllib.parse
from typing import Any

import pytest
from handler import handler as handler_fn
from medialake_node_core.credentials import ENV_VAR, CredentialStore, clear_credential_cache
from medialake_node_core.external_http import ExternalHttp
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeCredentialError, NodeInput, NodeThrottledError

_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ0bWRiLXRlc3QifQ.dGVzdC1zaWduYXR1cmUtWFla"
_ROTATED = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ0bWRiLXJvdGF0ZWQifQ.cm90YXRlZC1zaWctQUJD"
#: A v3 API Key: 32 hex characters, which TMDB accepts only as ``api_key``.
_V3_KEY = "0123456789abcdef0123456789abcdef"
_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:m2-dev/t-1/integration/int-tmdb-AbCdEf"
_MANIFEST = pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json"


class FakeSecrets:
    def __init__(self) -> None:
        self.token, self.version = _TOKEN, "v1"

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        return {"SecretString": json.dumps({"apiKey": self.token}), "VersionId": self.version}


class _Resp:
    def __init__(self, status: int, headers: dict[str, str], body: dict[str, Any]) -> None:
        self.status = status
        self._headers = headers
        self._body = json.dumps(body).encode()

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers.items())

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk


class FakeTmdb:
    """Replays canned responses in order; records every request put on the wire."""

    def __init__(self, responses: list[tuple[int, dict[str, str], dict[str, Any]]]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        tmdb = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                tmdb.requests.append({"host": host, "path": path, "headers": dict(headers)})

            def getresponse(self):
                return _Resp(*tmdb._responses.pop(0))

            def close(self):
                pass

        return _Conn()

    def query(self, index: int) -> dict[str, list[str]]:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.requests[index]["path"]).query)


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_credential_cache()
    yield
    clear_credential_cache()


@pytest.fixture()
def secrets() -> FakeSecrets:
    return FakeSecrets()


def _make_ctx(
    tmdb: FakeTmdb,
    secrets: FakeSecrets,
    config_overrides: dict[str, Any] | None = None,
    *,
    bound: bool = True,
) -> NodeContext:
    config: dict[str, Any] = {
        "integration": "int-tmdb",
        "title": "Inception",
        "year": "2010",
        "media_type": "movie",
        "language": "en-US",
    }
    if config_overrides is not None:
        config.update(config_overrides)
    env = {}
    if bound:
        env[ENV_VAR] = json.dumps(
            {
                "integration": {
                    "integrationId": "int-tmdb",
                    "secretArn": _ARN,
                    "authMethod": "api_key",
                    "provider": "tmdb",
                    "hosts": ["api.themoviedb.org"],
                }
            }
        )
    store = CredentialStore(env=env, secrets_client=secrets, sleep=lambda _s: None)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="tmdb-lookup",
        instance_id="inst-1",
        version="1.1.0",
        config=config,
        logger=logging.getLogger("test-tmdb-lookup"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
        credentials=store,
        external_http=ExternalHttp(
            credentials=store,
            resolver=lambda host, port: ["93.184.216.34"],
            connection_factory=tmdb.factory,
            sleep=lambda _s: None,
        ),
    )


def _search_response(results: list[dict[str, Any]]) -> tuple[int, dict, dict]:
    return (200, {}, {"page": 1, "results": results, "total_results": len(results)})


def _movie_details_response() -> tuple[int, dict, dict]:
    return (
        200,
        {},
        {
            "id": 27205,
            "title": "Inception",
            "original_title": "Inception",
            "overview": "A thief who steals corporate secrets through dream-sharing.",
            "release_date": "2010-07-15",
            "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
            "poster_path": "/poster.jpg",
            "backdrop_path": "/backdrop.jpg",
            "vote_average": 8.4,
            "popularity": 91.2,
            "original_language": "en",
            "credits": {
                "cast": [
                    {"name": "Leopold Marchetti", "character": "Cobb", "order": 0},
                    {"name": "Julian Gray-Alder", "character": "Arthur", "order": 1},
                ]
            },
        },
    )


def _match_responses() -> list[tuple[int, dict, dict]]:
    return [_search_response([{"id": 27205, "title": "Inception"}]), _movie_details_response()]


# ---------------------------------------------------------------------------
# Lookup behaviour
# ---------------------------------------------------------------------------


def test_movie_match_returns_shaped_metadata(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb(_match_responses())
    out = handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))

    assert out.routing_key == "match"
    assert out.data["outcome"] == "match"
    assert out.data["tmdb_id"] == 27205
    assert out.data["media_type"] == "movie"
    metadata = out.data["metadata"]
    assert metadata["title"] == "Inception"
    assert metadata["overview"].startswith("A thief")
    assert metadata["release_date"] == "2010-07-15"
    assert metadata["genres"] == ["Action", "Science Fiction"]
    assert metadata["cast"] == [
        {"name": "Leopold Marchetti", "character": "Cobb"},
        {"name": "Julian Gray-Alder", "character": "Arthur"},
    ]
    assert metadata["artwork"] == {
        "poster_url": "https://image.tmdb.org/t/p/original/poster.jpg",
        "backdrop_url": "https://image.tmdb.org/t/p/original/backdrop.jpg",
    }
    assert metadata["vote_average"] == 8.4

    assert tmdb.requests[0]["path"].startswith("/3/search/movie?")
    assert tmdb.query(0)["query"] == ["Inception"]
    assert tmdb.query(0)["year"] == ["2010"]
    assert tmdb.requests[1]["path"].startswith("/3/movie/27205?")
    assert tmdb.query(1)["append_to_response"] == ["credits"]


def test_no_results_routes_no_match(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb([_search_response([])])
    out = handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))

    assert out.routing_key == "no_match"
    assert out.data["query"] == {"title": "Inception", "year": "2010", "media_type": "movie"}
    assert len(tmdb.requests) == 1


def test_title_interpolates_from_inputs(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb(_match_responses())
    ctx = _make_ctx(tmdb, secrets, {"title": "{{asset.title}}", "year": ""})
    handler_fn.__wrapped__(ctx, NodeInput(data={"asset": {"title": "Inception"}}))
    assert tmdb.query(0)["query"] == ["Inception"]


def test_empty_title_falls_back_to_upstream_title(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb(_match_responses())
    ctx = _make_ctx(tmdb, secrets, {"title": "", "year": ""})
    handler_fn.__wrapped__(ctx, NodeInput(data={"title": "Inception"}))
    assert tmdb.query(0)["query"] == ["Inception"]


def test_tv_search_uses_tv_endpoint_and_first_air_date_year(secrets: FakeSecrets) -> None:
    tv_details = (
        200,
        {},
        {
            "id": 1396,
            "name": "Breaking Bad",
            "original_name": "Breaking Bad",
            "overview": "A chemistry teacher turns to crime.",
            "first_air_date": "2008-01-20",
            "genres": [{"id": 18, "name": "Drama"}],
            "poster_path": "/bb.jpg",
            "backdrop_path": None,
            "vote_average": 8.9,
            "popularity": 500.1,
            "original_language": "en",
            "credits": {"cast": [{"name": "Bryce Corwin", "character": "Walter White"}]},
        },
    )
    tmdb = FakeTmdb([_search_response([{"id": 1396, "name": "Breaking Bad"}]), tv_details])
    ctx = _make_ctx(tmdb, secrets, {"title": "Breaking Bad", "year": "2008", "media_type": "tv"})
    out = handler_fn.__wrapped__(ctx, NodeInput(data={}))

    assert tmdb.requests[0]["path"].startswith("/3/search/tv?")
    assert tmdb.query(0)["first_air_date_year"] == ["2008"]
    assert "year" not in tmdb.query(0)
    assert tmdb.requests[1]["path"].startswith("/3/tv/1396?")
    assert out.data["media_type"] == "tv"
    assert out.data["metadata"]["title"] == "Breaking Bad"
    assert out.data["metadata"]["artwork"] == {
        "poster_url": "https://image.tmdb.org/t/p/original/bb.jpg"
    }


# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------


def test_429_raises_throttled_with_retry_after(secrets: FakeSecrets) -> None:
    # The client retries a 429 twice itself (honouring Retry-After) before giving up.
    tmdb = FakeTmdb([(429, {"Retry-After": "7"}, {})] * 3)
    with pytest.raises(NodeThrottledError, match="Retry-After: 7"):
        handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))
    assert len(tmdb.requests) == 3


def test_401_raises_credential_error(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb([(401, {}, {"status_message": "Invalid API key"})])
    with pytest.raises(NodeCredentialError) as info:
        handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))
    assert "Invalid API key" not in str(info.value)
    # The secret's version did not change, so the request was not retried.
    assert len(tmdb.requests) == 1


def test_unbound_integration_fails_before_any_request(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb([])
    with pytest.raises(NodeCredentialError, match="not configured"):
        handler_fn.__wrapped__(_make_ctx(tmdb, secrets, bound=False), NodeInput(data={}))
    assert tmdb.requests == []


# ---------------------------------------------------------------------------
# Credential discipline
# ---------------------------------------------------------------------------


def test_token_goes_only_as_a_bearer_header_to_tmdb(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb(_match_responses())
    handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))

    assert tmdb.requests, "expected TMDB requests to be made"
    for request in tmdb.requests:
        assert request["host"] == "api.themoviedb.org"
        assert request["headers"]["Authorization"] == f"Bearer {_TOKEN}"
        assert _TOKEN not in request["path"]
        assert "api_key" not in request["path"]


def test_token_never_in_output(secrets: FakeSecrets) -> None:
    tmdb = FakeTmdb(_match_responses())
    out = handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))
    assert _TOKEN not in json.dumps(out.data)


def test_a_v3_api_key_goes_as_the_api_key_parameter(secrets: FakeSecrets) -> None:
    # Measured against TMDB: a v3 key is 200 as ``api_key`` and 401 as a Bearer.
    secrets.token = _V3_KEY
    tmdb = FakeTmdb(_match_responses())
    out = handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))

    assert out.routing_key == "match"
    for index, request in enumerate(tmdb.requests):
        assert request["host"] == "api.themoviedb.org"
        assert "Authorization" not in request["headers"]
        assert tmdb.query(index)["api_key"] == [_V3_KEY]
    assert _V3_KEY not in json.dumps(out.data)


def test_a_v3_api_key_rejected_is_a_credential_error(secrets: FakeSecrets) -> None:
    secrets.token = _V3_KEY
    tmdb = FakeTmdb([(401, {}, {"status_message": "Invalid API key"})])
    with pytest.raises(NodeCredentialError) as info:
        handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))
    assert _V3_KEY not in str(info.value)


def test_a_rotated_token_is_picked_up_without_failing_the_run(secrets: FakeSecrets) -> None:
    # This container cached the old token; TMDB has already revoked it.
    tmdb = FakeTmdb([(401, {}, {}), *_match_responses()])
    ctx = _make_ctx(tmdb, secrets)
    ctx.credentials.require("integration")  # warm the cache with the old value
    secrets.token, secrets.version = _ROTATED, "v2"

    out = handler_fn.__wrapped__(ctx, NodeInput(data={}))

    assert out.routing_key == "match"
    assert [r["headers"]["Authorization"] for r in tmdb.requests] == [
        f"Bearer {_TOKEN}",
        f"Bearer {_ROTATED}",
        f"Bearer {_ROTATED}",
    ]


def test_manifest_binds_the_token_to_the_tmdb_api_host() -> None:
    manifest = json.loads(_MANIFEST.read_text())
    (field,) = [f for f in manifest["parameters"] if f["type"] == "integration_reference"]
    assert field["name"] == "integration"
    assert field["required"] is True
    assert field["provider"] == "tmdb"
    assert field["hosts"] == ["api.themoviedb.org"]
    assert field["integration_type"] == "pipeline_node"
    # A key reference is never an expression (R4's `allow_expression`, off by default;
    # it was `supports_variables: false` before the parameter contract).
    assert field.get("allow_expression", False) is False


# ---------------------------------------------------------------------------
# Output contract — the declared output_schema is what the handler returns
# ---------------------------------------------------------------------------
#
# G15 resolves every shipped {{nodes.<alias>.output.<path>}} reference against the
# manifest's output_schema, and the canvas reference picker offers exactly those
# paths. These run the real handler and hold each handle's declaration to it, both
# ways: nothing declared is missing and nothing returned is undeclared.


def test_match_output_matches_the_declared_schema(secrets: FakeSecrets) -> None:
    out = handler_fn.__wrapped__(
        _make_ctx(FakeTmdb(_match_responses()), secrets), NodeInput(data={})
    )
    assert out.routing_key == "match"
    assert_output_matches_manifest(
        out.data, load_manifest(_MANIFEST), handle="match", label="match"
    )


def test_a_match_without_artwork_still_matches_the_schema(secrets: FakeSecrets) -> None:
    status, headers, details = _movie_details_response()
    details = {**details, "poster_path": None, "backdrop_path": None}
    tmdb = FakeTmdb([_search_response([{"id": 27205}]), (status, headers, details)])
    out = handler_fn.__wrapped__(_make_ctx(tmdb, secrets), NodeInput(data={}))
    assert out.data["metadata"]["artwork"] == {}
    assert_output_matches_manifest(
        out.data,
        load_manifest(_MANIFEST),
        handle="match",
        # Declared as "absent when TMDB has no such image"; the relative paths stay,
        # null, so a consumer can tell "no poster" from "not looked up".
        absent_ok={"metadata.artwork.poster_url", "metadata.artwork.backdrop_url"},
        label="match, no artwork",
    )


def test_no_match_output_matches_the_declared_schema(secrets: FakeSecrets) -> None:
    out = handler_fn.__wrapped__(
        _make_ctx(FakeTmdb([_search_response([])]), secrets), NodeInput(data={})
    )
    assert out.routing_key == "no_match"
    assert_output_matches_manifest(
        out.data, load_manifest(_MANIFEST), handle="no_match", label="no_match"
    )
