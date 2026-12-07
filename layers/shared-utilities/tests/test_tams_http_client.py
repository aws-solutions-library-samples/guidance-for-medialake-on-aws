"""Fixture-driven tests for the concrete TAMS HTTP client."""

from __future__ import annotations

import base64
import json
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from shared_utilities.http_client import RETRY_DISABLED, HttpResponse, RetryPolicy
from shared_utilities.http_exceptions import HttpNotFoundError, HttpUnauthorizedError
from shared_utilities.tams import (
    CognitoTokenProvider,
    FakeTamsClient,
    StaticTokenProvider,
    TamsAuthenticationError,
    TamsClient,
    TamsFlowDefinition,
    TamsHttpClient,
    TamsHttpClientConfig,
    TamsResponseError,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
    TamsWebhookConfig,
    TamsWebhookEvent,
    TamsWebhookStatus,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "tams-http-client.json"
ENDPOINT = "https://tams.example.test/Prod"
TOKEN_URL = "https://auth.example.test/oauth2/token"


def _fixture() -> dict[str, Any]:
    with FIXTURE_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _response(payload: Any = None, *, headers: dict[str, str] | None = None) -> HttpResponse:
    return HttpResponse(
        status_code=200,
        headers=headers or {},
        body="" if payload is None else json.dumps(payload),
        elapsed_ms=1,
        attempts=1,
    )


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    params: dict[str, str] | None
    json_body: Any
    data: Any
    headers: dict[str, str]
    retry_policy: RetryPolicy | None


class ScriptedHttpClient:
    def __init__(self, *responses: HttpResponse | Exception) -> None:
        self.responses = deque(responses)
        self.requests: list[RecordedRequest] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
        retry_policy: RetryPolicy | None = None,
        **_kwargs: Any,
    ) -> HttpResponse:
        self.requests.append(
            RecordedRequest(
                method=method,
                path=path,
                params=params,
                json_body=json_body,
                data=data,
                headers=headers or {},
                retry_policy=retry_policy,
            )
        )
        result = self.responses.popleft()
        if isinstance(result, Exception):
            raise result
        return result

    def post(self, path: str, **kwargs: Any) -> HttpResponse:
        return self.request("POST", path, **kwargs)


class StubTokens:
    def __init__(self, *tokens: str) -> None:
        self.tokens = deque(tokens)
        self.current: str | None = None
        self.invalidated: list[str] = []

    def access_token(self) -> str:
        if self.current is None:
            self.current = self.tokens.popleft()
        return self.current

    def invalidate(self, token: str) -> None:
        self.invalidated.append(token)
        if token == self.current:
            self.current = None


def _config(**overrides: Any) -> TamsHttpClientConfig:
    values = {
        "endpoint": ENDPOINT,
        "token_url": TOKEN_URL,
        "client_id": "client-id",
        "client_secret": "client-secret",
        "scope": "tams-api/read tams-api/write tams-api/delete",
    }
    values.update(overrides)
    return TamsHttpClientConfig(**values)


def _client(
    http: ScriptedHttpClient,
    *,
    tokens: StubTokens | None = None,
) -> TamsHttpClient:
    return TamsHttpClient(
        _config(),
        http_client=http,  # type: ignore[arg-type]
        token_provider=tokens or StubTokens("access-token"),
    )


def _webhook_config(data: dict[str, Any]) -> TamsWebhookConfig:
    return TamsWebhookConfig(
        url=data["url"],
        events=tuple(TamsWebhookEvent(value) for value in data["events"]),
        source_ids=tuple(data["source_ids"]),
        source_collected_by_ids=tuple(data["source_collected_by_ids"]),
        flow_collected_by_ids=tuple(data["flow_collected_by_ids"]),
        accept_get_urls=tuple(data["accept_get_urls"]),
        accept_storage_ids=tuple(data["accept_storage_ids"]),
        presigned=data["presigned"],
        verbose_storage=data["verbose_storage"],
        include_object_timerange=data.get("include_object_timerange", True),
        api_key_name=data["api_key_name"],
        tags=data["tags"],
    )


def test_config_requires_safe_https_urls_and_hides_secret():
    with pytest.raises(ValueError, match="https URL"):
        _config(endpoint="http://tams.example.test/Prod")
    with pytest.raises(ValueError, match="without credentials"):
        _config(token_url="https://user:password@auth.example.test/oauth2/token")
    with pytest.raises(ValueError, match="scope cannot be empty"):
        _config(scope=" ")

    config = _config(client_secret="never-print-this")

    assert "never-print-this" not in repr(config)


def test_cognito_provider_caches_then_refreshes_token_without_posting_secret():
    clock = [1000.0]
    http = ScriptedHttpClient(
        _response({"access_token": "token-one", "token_type": "Bearer", "expires_in": 100}),
        _response({"access_token": "token-two", "token_type": "bearer", "expires_in": 100}),
    )
    provider = CognitoTokenProvider(
        token_url=TOKEN_URL,
        client_id="client-id",
        client_secret="client-secret",
        scope="tams-api/read",
        refresh_skew_seconds=10,
        http_client=http,  # type: ignore[arg-type]
        clock=lambda: clock[0],
    )

    assert provider.access_token() == "token-one"
    clock[0] = 1089
    assert provider.access_token() == "token-one"
    clock[0] = 1090
    assert provider.access_token() == "token-two"
    assert len(http.requests) == 2
    assert http.requests[0].data == "grant_type=client_credentials&scope=tams-api%2Fread"
    assert "client-secret" not in http.requests[0].data
    assert http.requests[0].headers["Authorization"] == (
        "Basic " + base64.b64encode(b"client-id:client-secret").decode("ascii")
    )
    assert "client-secret" not in repr(provider)
    assert "token-one" not in repr(provider)


@pytest.mark.parametrize(
    "payload",
    (
        [],
        {"token_type": "Bearer", "expires_in": 3600},
        {"access_token": "token", "token_type": "Basic", "expires_in": 3600},
        {"access_token": "token", "token_type": "Bearer", "expires_in": 0},
    ),
)
def test_cognito_provider_rejects_invalid_token_responses(payload: Any):
    provider = CognitoTokenProvider(
        token_url=TOKEN_URL,
        client_id="client-id",
        client_secret="client-secret",
        scope="tams-api/read",
        http_client=ScriptedHttpClient(_response(payload)),  # type: ignore[arg-type]
    )

    with pytest.raises(TamsAuthenticationError):
        provider.access_token()


def test_list_sources_follows_link_to_exhaustion_and_normalizes_fixture():
    fixture = _fixture()
    http = ScriptedHttpClient(
        _response(
            fixture["source_pages"][0],
            headers={"Link": '<https://tams.example.test/Prod/sources?page=source-2>; rel="next"'},
        ),
        _response(fixture["source_pages"][1]),
    )
    client = _client(http)

    sources = client.list_sources()

    assert isinstance(client, TamsClient)
    assert [source.id for source in sources] == [
        "11111111-1111-4111-8111-111111111111",
        "33333333-3333-4333-8333-333333333333",
    ]
    assert sources[0].description == "Primary live channel"
    assert http.requests[0].path == "/sources"
    assert http.requests[1].path == "/sources?page=source-2"
    assert all(
        request.headers["Authorization"] == "Bearer access-token" for request in http.requests
    )


def test_default_tams_http_client_does_not_propagate_internal_context_headers():
    client = TamsHttpClient(_config())

    assert client._http._config.propagate_context is False


def test_list_flows_filters_by_source_and_normalizes_dates():
    fixture = _fixture()
    http = ScriptedHttpClient(_response([fixture["flow"]]))
    client = _client(http)

    flows = client.list_flows(source_id=fixture["flow"]["source_id"])

    assert len(flows) == 1
    assert flows[0].segments_updated.isoformat() == "2026-08-19T14:03:08+00:00"
    assert http.requests[0].params == {"source_id": fixture["flow"]["source_id"]}


def test_get_segments_exhausts_pages_and_selects_presigned_urls_without_labels():
    fixture = _fixture()
    flow_id = fixture["flow"]["id"]
    http = ScriptedHttpClient(
        _response(
            fixture["segment_pages"][0],
            headers={
                "link": (
                    f"<{ENDPOINT}/flows/{flow_id}/segments?"
                    "timerange=%5B1787148000%3A0_1787148012%3A0%29&"
                    "reverse_order=false&presigned=true&include_object_timerange=true&"
                    'page=segment-2>; rel="next"'
                )
            },
        ),
        _response(fixture["segment_pages"][1]),
    )
    client = _client(http)

    segments = client.get_segments(
        flow_id,
        timerange=TamsTimeRange.parse("[1787148000:0_1787148012:0)"),
    )

    assert [segment.object_id for segment in segments] == ["segment-000", "segment-001"]
    assert segments[0].media_url.endswith("000.ts?signature=one")
    assert segments[0].init_media_url.endswith("init.mp4?signature=init")
    assert segments[0].object_timerange == TamsTimeRange.parse("[0:0_6:0)")
    assert segments[0].ts_offset == TamsTimestamp.parse("1787148000:0")
    assert segments[1].ts_offset == TamsTimestamp.parse("0:0")
    assert "preferred-looking-label" not in repr(segments[0])
    assert segments[0].media_url not in repr(segments[0])
    assert http.requests[0].params == {
        "timerange": "[1787148000:0_1787148012:0)",
        "reverse_order": "false",
        "presigned": "true",
        "include_object_timerange": "true",
        "limit": "300",
    }
    assert http.requests[1].path.endswith("page=segment-2")


def test_get_segments_accepts_legal_non_half_open_ranges():
    segment = deepcopy(_fixture()["segment_pages"][0][0])
    segment["timerange"] = "[1787148000:0]"
    segment["object_timerange"] = "[0:0_6:0]"
    http = ScriptedHttpClient(_response([segment]))
    client = _client(http)

    result = client.get_segments(
        _fixture()["flow"]["id"],
        timerange=TamsTimeRange.from_start(TamsTimestamp.parse("1787148000:0")),
    )

    assert result[0].timerange.instantaneous
    assert str(result[0].object_timerange) == "[0:0_6:0]"
    assert http.requests[0].params["timerange"] == "[1787148000:0_"


def test_get_segments_canonicalizes_schema_valid_optional_markers():
    segment = deepcopy(_fixture()["segment_pages"][0][0])
    segment["timerange"] = "1787148000:0_1787148006:0)"
    segment["object_timerange"] = "[0:0_6:0"

    result = _client(ScriptedHttpClient(_response([segment]))).get_segments(
        _fixture()["flow"]["id"],
        timerange=TamsTimeRange.parse("[1787148000:0_1787148006:0)"),
    )

    assert str(result[0].timerange) == "[1787148000:0_1787148006:0)"
    assert str(result[0].object_timerange) == "[0:0_6:0]"


@pytest.mark.parametrize(
    ("field_name", "value"),
    (
        ("timerange", "[1787148000:0_1787148006:0)junk"),
        ("timerange", "[1787148000:0_"),
        ("timerange", "()"),
        ("timerange", "(1787148000:0_1787148006:0]"),
        ("object_timerange", "(0:0)"),
        ("object_timerange", "_"),
        ("object_timerange", ""),
    ),
)
def test_invalid_segment_ranges_raise_response_error(field_name: str, value: str):
    segment = deepcopy(_fixture()["segment_pages"][0][0])
    segment[field_name] = value

    with pytest.raises(TamsResponseError, match="segment response contains invalid fields"):
        _client(ScriptedHttpClient(_response([segment]))).get_segments(
            _fixture()["flow"]["id"],
            timerange=TamsTimeRange.parse("[1787148000:0_1787148006:0)"),
        )


def test_segment_without_presigned_url_is_rejected():
    segment = deepcopy(_fixture()["segment_pages"][0][0])
    segment["get_urls"] = [{"label": "any-label", "url": "https://unsigned.example.test/000.ts"}]

    with pytest.raises(TamsResponseError, match="no presigned get URL"):
        _client(ScriptedHttpClient(_response([segment]))).get_segments(
            _fixture()["flow"]["id"],
            timerange=TamsTimeRange.parse("[1787148000:0_1787148006:0)"),
        )


def test_segment_with_init_object_without_presigned_url_is_rejected():
    segment = deepcopy(_fixture()["segment_pages"][0][0])
    segment["init_object"]["get_urls"] = []

    with pytest.raises(TamsResponseError, match="segment-000 init"):
        _client(ScriptedHttpClient(_response([segment]))).get_segments(
            _fixture()["flow"]["id"],
            timerange=TamsTimeRange.parse("[1787148000:0_1787148006:0)"),
        )


def test_pagination_rejects_cross_origin_base_path_escape_and_cycles():
    cross_origin = _client(
        ScriptedHttpClient(
            _response(
                [],
                headers={"Link": '<https://attacker.example.test/sources?page=2>; rel="next"'},
            )
        )
    )
    with pytest.raises(TamsResponseError, match="configured API origin"):
        cross_origin.list_sources()

    escaped = _client(
        ScriptedHttpClient(
            _response(
                [],
                headers={"Link": '<https://tams.example.test/other?page=2>; rel="next"'},
            )
        )
    )
    with pytest.raises(TamsResponseError, match="base path"):
        escaped.list_sources()

    dot_segment = _client(
        ScriptedHttpClient(
            _response(
                [],
                headers={
                    "Link": '<https://tams.example.test/Prod/%2e%2e/service?page=2>; rel="next"'
                },
            )
        )
    )
    with pytest.raises(TamsResponseError, match="unsafe path"):
        dot_segment.list_sources()

    cycle_link = '<https://tams.example.test/Prod/sources?page=2>; rel="next"'
    cycle = _client(
        ScriptedHttpClient(
            _response([], headers={"Link": cycle_link}),
            _response([], headers={"Link": cycle_link}),
        )
    )
    with pytest.raises(TamsResponseError, match="repeated next link"):
        cycle.list_sources()


def test_pagination_accepts_explicit_default_https_port():
    http = ScriptedHttpClient(
        _response(
            [],
            headers={"Link": '<https://tams.example.test:443/Prod/sources?page=2>; rel="next"'},
        ),
        _response([]),
    )
    client = _client(http)

    assert client.list_sources() == ()
    assert [(request.method, request.path) for request in http.requests] == [
        ("GET", "/sources"),
        ("GET", "/sources?page=2"),
    ]


def test_pagination_stops_when_link_header_has_no_next():
    fixture = _fixture()
    http = ScriptedHttpClient(
        _response(
            fixture["source_pages"][0],
            headers={
                "Link": '<https://tams.example.test/Prod/sources>; rel="first", '
                '<https://tams.example.test/Prod/sources?page=source-0>; rel="prev"'
            },
        )
    )
    client = _client(http)

    # A terminal page still advertises prev/first links; that is the end of
    # pagination, not a malformed response, and its items must be returned.
    assert [source.id for source in client.list_sources()] == [
        "11111111-1111-4111-8111-111111111111"
    ]
    assert [(request.method, request.path) for request in http.requests] == [("GET", "/sources")]


def test_pagination_rejects_multiple_distinct_next_links():
    http = ScriptedHttpClient(
        _response(
            [],
            headers={
                "Link": '<https://tams.example.test/Prod/sources?page=2>; rel="next", '
                '<https://tams.example.test/Prod/sources?page=3>; rel="next"'
            },
        )
    )

    with pytest.raises(TamsResponseError, match="exactly one next link"):
        _client(http).list_sources()


@pytest.mark.parametrize(
    "method",
    ("list_flows", "get_segments", "get_webhook", "update_webhook", "delete_webhook"),
)
def test_resource_paths_reject_invalid_ids(method: str):
    client = _client(ScriptedHttpClient())

    with pytest.raises(ValueError, match="invalid TAMS resource id"):
        if method == "list_flows":
            client.list_flows(source_id="../../service")
        elif method == "get_segments":
            client.get_segments(
                "../../service",
                timerange=TamsTimeRange.parse("[0:0_1:0)"),
            )
        elif method == "get_webhook":
            client.get_webhook("../../service")
        elif method == "update_webhook":
            client.update_webhook(
                "../../service",
                _webhook_config(_fixture()["webhook"]),
                api_key_value="key",
                tags={"connector_id": "c"},
            )
        else:
            client.delete_webhook("../../service")


def _jwt(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.signature"


def _grant_provider(http: ScriptedHttpClient, scope: str = "tams-api/read") -> CognitoTokenProvider:
    return CognitoTokenProvider(
        token_url=TOKEN_URL,
        client_id="client-id",
        client_secret="client-secret",
        scope=scope,
        http_client=http,  # type: ignore[arg-type]
    )


def test_fetch_grant_reads_scopes_from_the_jwt_claim_first():
    token = _jwt({"scope": "tams-api/read tams-api/write"})
    http = ScriptedHttpClient(
        _response(
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": 60,
                "scope": "tams-api/admin",
            }
        )
    )

    grant = _grant_provider(http).fetch_grant()

    assert grant.granted_scopes == {"tams-api/read", "tams-api/write"}
    assert grant.expires_in == 60
    assert token not in repr(grant)


def test_fetch_grant_falls_back_to_the_response_scope_then_the_requested_one():
    with_field = ScriptedHttpClient(
        _response(
            {"access_token": "opaque", "token_type": "Bearer", "expires_in": 60, "scope": "a b"}
        )
    )
    assert _grant_provider(with_field).fetch_grant().granted_scopes == {"a", "b"}

    without = ScriptedHttpClient(
        _response({"access_token": "opaque", "token_type": "Bearer", "expires_in": 60})
    )
    grant = _grant_provider(without, "tams-api/read tams-api/write").fetch_grant()
    assert grant.granted_scopes == {"tams-api/read", "tams-api/write"}


def test_fetch_grant_is_uncached_and_sends_the_same_form_as_access_token():
    body = {"access_token": "t", "token_type": "Bearer", "expires_in": 600}
    http = ScriptedHttpClient(_response(body), _response(body), _response(body))
    provider = _grant_provider(http)

    provider.access_token()
    provider.fetch_grant()
    provider.fetch_grant()

    assert len(http.requests) == 3
    assert {request.data for request in http.requests} == {
        "grant_type=client_credentials&scope=tams-api%2Fread"
    }


def test_static_token_provider_is_spent_after_invalidate():
    provider = StaticTokenProvider("token")
    assert provider.access_token() == "token"
    provider.invalidate("other")
    assert provider.access_token() == "token"
    provider.invalidate("token")
    with pytest.raises(TamsAuthenticationError, match="refused the token"):
        provider.access_token()


def test_get_service_reads_the_fixture_sample():
    http = ScriptedHttpClient(_response(_fixture()["service"]))

    info = _client(http).get_service()

    assert info.api_version == "7.0"
    assert info.type == "urn:x-tams:service.example"
    assert http.requests[0].method == "GET"
    assert http.requests[0].path == "/service"


@pytest.mark.parametrize(
    "body",
    ([], {"type": "x"}, {"api_version": 7}, {"api_version": ""}),
)
def test_get_service_refuses_a_body_that_is_not_a_service(body: Any):
    with pytest.raises(TamsResponseError):
        _client(ScriptedHttpClient(_response(body))).get_service()


def test_get_service_refuses_a_non_json_body():
    response = HttpResponse(status_code=200, headers={}, body="<html>", elapsed_ms=1, attempts=1)
    with pytest.raises(TamsResponseError):
        _client(ScriptedHttpClient(response)).get_service()


def test_get_service_with_a_static_token_makes_one_request_on_401():
    unauthorized = HttpUnauthorizedError(
        "refused", upstream_status_code=401, endpoint=f"{ENDPOINT}/service", service_name="t"
    )
    http = ScriptedHttpClient(unauthorized)
    client = TamsHttpClient(
        _config(),
        http_client=http,  # type: ignore[arg-type]
        token_provider=StaticTokenProvider("token"),
    )

    with pytest.raises(TamsAuthenticationError):
        client.get_service()
    assert len(http.requests) == 1


def test_401_invalidates_cached_token_and_retries_once():
    unauthorized = HttpUnauthorizedError(
        "expired",
        upstream_status_code=401,
        endpoint=f"{ENDPOINT}/sources",
        service_name="tams-api",
    )
    http = ScriptedHttpClient(unauthorized, _response([]))
    tokens = StubTokens("expired-token", "refreshed-token")

    assert _client(http, tokens=tokens).list_sources() == ()
    assert tokens.invalidated == ["expired-token"]
    assert [request.headers["Authorization"] for request in http.requests] == [
        "Bearer expired-token",
        "Bearer refreshed-token",
    ]


def test_403_does_not_refresh_token():
    forbidden = HttpUnauthorizedError(
        "forbidden",
        upstream_status_code=403,
        endpoint=f"{ENDPOINT}/sources",
        service_name="tams-api",
    )
    tokens = StubTokens("valid-token", "unused-token")

    with pytest.raises(HttpUnauthorizedError):
        _client(ScriptedHttpClient(forbidden), tokens=tokens).list_sources()
    assert tokens.invalidated == []


def test_webhook_list_create_update_delete_preserves_fields_but_not_secret():
    fixture = _fixture()
    listed = fixture["webhook"]
    created = {**listed, "status": "created"}
    updated = {**listed, "status": "disabled"}
    http = ScriptedHttpClient(
        _response([listed]),
        _response(created),
        _response(updated),
        _response(),
    )
    client = _client(http)
    config = _webhook_config(listed)
    secret = "write-only-webhook-secret"

    webhooks = client.list_webhooks()
    created_model = client.create_webhook(config, api_key_value=secret)
    disabled = TamsWebhookConfig(
        url=config.url,
        events=config.events,
        source_ids=config.source_ids,
        source_collected_by_ids=config.source_collected_by_ids,
        flow_collected_by_ids=config.flow_collected_by_ids,
        accept_get_urls=config.accept_get_urls,
        accept_storage_ids=config.accept_storage_ids,
        presigned=config.presigned,
        verbose_storage=config.verbose_storage,
        include_object_timerange=config.include_object_timerange,
        api_key_name=config.api_key_name,
        status=TamsWebhookStatus.DISABLED,
        tags=config.tags,
    )
    updated_model = client.update_webhook(
        listed["id"], disabled, api_key_value=secret, tags=config.tags
    )
    client.delete_webhook(listed["id"])

    assert webhooks[0].status is TamsWebhookStatus.STARTED
    assert webhooks[0].config.status is TamsWebhookStatus.CREATED
    assert webhooks[0].config.include_object_timerange is None
    assert created_model.status is TamsWebhookStatus.CREATED
    assert created_model.config.include_object_timerange is None
    assert updated_model.status is TamsWebhookStatus.DISABLED
    assert http.requests[1].json_body["api_key_value"] == secret
    assert http.requests[1].json_body["accept_get_urls"] == []
    assert http.requests[1].json_body["include_object_timerange"] is True
    assert http.requests[1].retry_policy is RETRY_DISABLED
    assert http.requests[2].json_body["id"] == listed["id"]
    assert http.requests[2].json_body["status"] == "disabled"
    assert http.requests[3].method == "DELETE"
    assert secret not in repr(client)
    assert secret not in repr(created_model)
    assert secret not in repr(updated_model)


def test_webhook_error_response_is_normalized():
    webhook = {
        **_fixture()["webhook"],
        "status": "error",
        "error": {
            "type": "delivery_failed",
            "summary": "Endpoint rejected the event",
            "time": "2026-08-19T14:03:08Z",
            "traceback": ["POST returned 500"],
        },
    }

    result = _client(ScriptedHttpClient(_response([webhook]))).list_webhooks()[0]

    assert result.status is TamsWebhookStatus.ERROR
    assert result.config.status is TamsWebhookStatus.CREATED
    assert result.error.type == "delivery_failed"
    assert result.error.time.isoformat() == "2026-08-19T14:03:08+00:00"


# --- The read surface the live-source connector uses: point reads, collection walks,
# edge segments and single-page Source listing.

AUDIO = "3103e690-a858-420c-9023-c339644cc8bc"
VIDEO = "d5ab5599-ab31-4371-8eb1-36fd71c4d261"


def test_list_flows_carries_the_collection_and_essence_a_parent_names():
    fixture = _fixture()
    parent = {
        **fixture["flow"],
        "container": None,
        "essence_parameters": {"frame_width": 1920},
        "flow_collection": [{"id": AUDIO, "role": "audio"}, {"id": VIDEO, "role": "video"}],
    }
    flows = _client(ScriptedHttpClient(_response([parent]))).list_flows(
        source_id=fixture["flow"]["source_id"]
    )

    assert flows[0].collected_flow_ids == (AUDIO, VIDEO)
    assert flows[0].declared_role(AUDIO) == "audio"
    assert dict(flows[0].essence_parameters) == {"frame_width": 1920}


def test_list_flows_keeps_an_unlabelled_member_and_defaults_absent_to_empty():
    fixture = _fixture()
    http = ScriptedHttpClient(
        _response([{**fixture["flow"], "flow_collection": [{"id": AUDIO}]}]),
        _response([{**fixture["flow"], "flow_collection": None}]),
    )
    client = _client(http)

    assert client.list_flows(source_id=fixture["flow"]["source_id"])[0].declared_role(AUDIO) is None
    assert client.list_flows(source_id=fixture["flow"]["source_id"])[0].flow_collection == ()


@pytest.mark.parametrize(
    "collection",
    ([{"role": "audio"}], [{"id": AUDIO, "role": "audio"}, {"id": AUDIO, "role": "video"}]),
)
def test_list_flows_refuses_a_malformed_collection(collection):
    fixture = _fixture()
    client = _client(
        ScriptedHttpClient(_response([{**fixture["flow"], "flow_collection": collection}]))
    )

    with pytest.raises(TamsResponseError):
        client.list_flows(source_id=fixture["flow"]["source_id"])


def test_list_flows_by_collection_parent_filters_even_when_the_store_does_not():
    parent = "33333333-3333-4333-8333-333333333333"
    fixture = _fixture()
    collected = {**fixture["flow"], "collected_by": [parent]}
    unrelated = {**fixture["flow"], "id": "55555555-5555-4555-8555-555555555555"}
    http = ScriptedHttpClient(_response([collected, unrelated]))

    flows = _client(http).list_flows(collected_by_ids=(parent,))

    assert [flow.id for flow in flows] == [collected["id"]]
    assert http.requests[0].params == {"collected_by_ids": parent}
    with pytest.raises(ValueError, match="exactly one"):
        _client(ScriptedHttpClient()).list_flows()


def test_get_flow_collection_returns_direct_member_ids():
    http = ScriptedHttpClient(_response([{"id": VIDEO, "role": "video"}, {"id": AUDIO}]))

    assert _client(http).get_flow_collection("22222222-2222-4222-8222-222222222222") == (
        VIDEO,
        AUDIO,
    )
    assert http.requests[0].path == "/flows/22222222-2222-4222-8222-222222222222/flow_collection"


def test_a_source_carries_the_per_essence_sources_it_collects():
    source = _fixture()["source_pages"][0][0]
    http = ScriptedHttpClient(
        _response({**source, "source_collection": [{"id": VIDEO, "role": "video"}, {"id": AUDIO}]})
    )

    returned = _client(http).get_source(source["id"])

    assert returned is not None
    assert returned.collected_source_ids == frozenset({VIDEO, AUDIO})
    assert http.requests[0].path == f"/sources/{source['id']}"


def test_a_flow_read_by_id_carries_duration_rates_edges_and_generation():
    parent = "cdd242f0-fd92-4a22-afcb-1057a7c29703"
    child = {
        "id": "8c1ebfd5-3aba-4ad1-9483-4c74785c0ae3",
        "source_id": "c9331ed8-e50b-49ae-8b5c-9aca9d92cb1b",
        "format": "urn:x-nmos:format:video",
        "container": "video/mp2t",
        "codec": "video/h264",
        "avg_bit_rate": 5000,
        "max_bit_rate": 6000,
        "segment_duration": {"numerator": 6, "denominator": 1},
        "collected_by": [parent],
        "flow_collection": None,
        "segments_updated": "2026-09-21T18:51:28Z",
        "tags": {},
    }
    http = ScriptedHttpClient(_response(child))

    returned = _client(http).get_flow(child["id"])

    assert isinstance(returned, TamsFlowDefinition)
    assert returned.collected_by == (parent,)
    assert returned.segments_updated == datetime(2026, 9, 21, 18, 51, 28, tzinfo=UTC)
    assert returned.max_bit_rate == 6000
    assert dict(returned.segment_duration) == {"numerator": 6, "denominator": 1}
    assert http.requests[0].path == f"/flows/{child['id']}"


def test_point_reads_return_none_for_missing_resources():
    not_found = HttpNotFoundError("missing", upstream_status_code=404, service_name="tams-api")
    client = _client(ScriptedHttpClient(not_found, not_found))

    assert client.get_source("11111111-1111-4111-8111-111111111111") is None
    assert client.get_flow("22222222-2222-4222-8222-222222222222") is None


@pytest.mark.parametrize(
    ("method", "reverse"), (("get_latest_segment", "true"), ("get_first_segment", "false"))
)
def test_edge_segments_read_one_item_of_one_page(method, reverse):
    fixture = _fixture()
    flow_id = fixture["flow"]["id"]
    item = fixture["segment_pages"][1][0]
    http = ScriptedHttpClient(
        _response(
            [item],
            headers={
                "link": f'<{ENDPOINT}/flows/{flow_id}/segments?limit=1&page=more>; rel="next"'
            },
        )
    )

    segment = getattr(_client(http), method)(flow_id)

    assert segment is not None and segment.object_id == item["object_id"]
    assert len(http.requests) == 1
    assert http.requests[0].params == {
        "timerange": "_",
        "reverse_order": reverse,
        "limit": "1",
        "presigned": "true",
        "include_object_timerange": "true",
    }
    assert getattr(_client(ScriptedHttpClient(_response([]))), method)(flow_id) is None


def test_list_sources_page_reads_one_page_and_the_next_key_header():
    pages = _fixture()["source_pages"]
    http = ScriptedHttpClient(_response(pages[0], headers={"X-Paging-NextKey": "key-2"}))

    page = _client(http).list_sources_page(limit=1, label="Example News")

    assert [source.id for source in page.items] == [item["id"] for item in pages[0]]
    assert page.next_page == "key-2"
    assert http.requests[0].path == "/sources"
    assert http.requests[0].params == {"limit": "1", "label": "Example News"}


def test_list_sources_page_falls_back_to_the_next_links_page_key_and_passes_it_back():
    pages = _fixture()["source_pages"]
    http = ScriptedHttpClient(
        _response(pages[0], headers={"Link": f'<{ENDPOINT}/sources?limit=1&page=abc>; rel="next"'}),
        _response(pages[1], headers={"Link": f'<{ENDPOINT}/sources>; rel="first"'}),
    )
    client = _client(http)

    first = client.list_sources_page(limit=1)
    last = client.list_sources_page(limit=1, page=first.next_page)

    assert first.next_page == "abc"
    assert last.next_page is None
    assert http.requests[1].params == {"limit": "1", "page": "abc"}


def test_list_sources_page_bounds_the_page_size():
    with pytest.raises(ValueError):
        _client(ScriptedHttpClient()).list_sources_page(limit=301)


def test_the_fake_pages_sources_by_offset():
    ids = [f"{n}1111111-1111-4111-8111-111111111111" for n in range(1, 6)]
    fake = FakeTamsClient(sources=[TamsSource(id=i, format="urn:x-nmos:format:multi") for i in ids])

    first = fake.list_sources_page(limit=2)
    second = fake.list_sources_page(limit=2, page=first.next_page)
    third = fake.list_sources_page(limit=2, page=second.next_page)

    assert [s.id for s in (*first.items, *second.items, *third.items)] == ids
    assert third.next_page is None


def test_get_page_answers_raw_json_and_the_store_relative_next_target():
    http = ScriptedHttpClient(
        _response(
            [{"object_id": "o1", "timerange": "[0:0_6:0)"}],
            headers={
                "Link": "<https://tams.example.test/Prod/flows/f1/segments?page=p2&limit=300>; "
                'rel="next"'
            },
        ),
        _response({"id": "f1", "source_id": "s1"}),
    )
    client = _client(http)

    body, target = client.get_page("/flows/f1/segments", params={"timerange": "[0:0_60:0)"})
    assert body == [{"object_id": "o1", "timerange": "[0:0_6:0)"}]
    # relative to the configured base path, ready to request again on the same client
    assert target == "/flows/f1/segments?page=p2&limit=300"
    assert client.get_page("/flows/f1") == ({"id": "f1", "source_id": "s1"}, None)


def test_get_page_refuses_a_next_link_off_the_store_origin():
    http = ScriptedHttpClient(
        _response([], headers={"Link": '<https://elsewhere.test/Prod/flows?page=2>; rel="next"'})
    )
    with pytest.raises(TamsResponseError):
        _client(http).get_page("/flows")


def test_a_flow_read_with_its_timerange_asks_for_it_and_parses_store_facts():
    flow = {
        "id": "8c1ebfd5-3aba-4ad1-9483-4c74785c0ae3",
        "source_id": "c9331ed8-e50b-49ae-8b5c-9aca9d92cb1b",
        "format": "urn:x-nmos:format:multi",
        "container": "video/mp2t",
        "read_only": False,
        "metadata_version": "v7",
        "created": "2026-10-09T17:45:50Z",
        "metadata_updated": "2026-10-09T17:45:51Z",
        "segments_updated": "2026-11-12T01:23:41Z",
        "timerange": "[1791564353:192999936_1794446380:340999936)",
    }
    http = ScriptedHttpClient(_response(flow))

    returned = _client(http).get_flow(flow["id"], include_timerange=True)

    assert http.requests[0].params == {"include_timerange": "true"}
    assert returned is not None
    assert returned.timerange is not None
    assert returned.timerange.start.total_nanoseconds == 1791564353192999936
    assert returned.read_only is False and returned.metadata_version == "v7"
    assert returned.created == datetime(2026, 10, 9, 17, 45, 50, tzinfo=UTC)


def test_a_plain_flow_read_sends_no_timerange_parameter():
    http = ScriptedHttpClient(_response(_fixture()["flow"]))
    _client(http).get_flow(_fixture()["flow"]["id"])
    assert http.requests[0].params is None


def test_list_flow_definitions_parses_whole_documents_from_one_list_request():
    fixture = _fixture()
    item = {
        **fixture["flow"],
        "avg_bit_rate": 5711200,
        "segment_duration": {"numerator": 7, "denominator": 1},
    }
    http = ScriptedHttpClient(_response([item]))

    flows = _client(http).list_flow_definitions(source_id=fixture["flow"]["source_id"])

    assert len(flows) == 1 and isinstance(flows[0], TamsFlowDefinition)
    assert flows[0].avg_bit_rate == 5711200
    assert flows[0].timerange is None
    assert http.requests[0].path == "/flows"
    assert http.requests[0].params == {"source_id": fixture["flow"]["source_id"]}
