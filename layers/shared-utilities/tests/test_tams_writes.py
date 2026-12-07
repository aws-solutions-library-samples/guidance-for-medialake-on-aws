"""Store writes for by-reference copies: the HTTP client and the fake store's rules."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from typing import Any

import pytest
from shared_utilities.http_client import RETRY_DISABLED, HttpResponse, RetryPolicy
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpUnauthorizedError,
)
from shared_utilities.tams import (
    FakeTamsClient,
    TamsDeleteRequestStatus,
    TamsFlow,
    TamsHttpClient,
    TamsHttpClientConfig,
    TamsSegment,
    TamsSegmentRef,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
    TamsWriteClient,
)

ENDPOINT = "https://tams.example.test/Prod"
ORIGIN_SOURCE = "aedfa17e-0000-4000-8000-000000000001"
ORIGIN_FLOW = "087bd52b-0000-4000-8000-000000000002"
CUT_SOURCE = "5a1d0000-0000-5000-8000-000000000003"
CUT_FLOW = "5a1d0000-0000-5000-8000-000000000004"
MEMBER_SOURCE = "5a1d0000-0000-5000-8000-000000000005"
MEMBER_FLOW = "5a1d0000-0000-5000-8000-000000000006"
REQUEST_ID = "de1e7e00-0000-4000-8000-000000000007"


# -- HTTP client ---------------------------------------------------------------------


def _response(
    payload: Any = None, *, status: int = 200, headers: dict[str, str] | None = None
) -> HttpResponse:
    return HttpResponse(
        status_code=status,
        headers=headers or {},
        body="" if payload is None else json.dumps(payload),
        elapsed_ms=1,
        attempts=1,
    )


@dataclass(frozen=True)
class Recorded:
    method: str
    path: str
    params: dict[str, str] | None
    json_body: Any
    headers: dict[str, str]
    retry_policy: RetryPolicy | None


class ScriptedHttp:
    def __init__(self, *responses: HttpResponse | Exception) -> None:
        self.responses = deque(responses)
        self.requests: list[Recorded] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        retry_policy: RetryPolicy | None = None,
        **_kwargs: Any,
    ) -> HttpResponse:
        self.requests.append(Recorded(method, path, params, json_body, headers or {}, retry_policy))
        result = self.responses.popleft()
        if isinstance(result, Exception):
            raise result
        return result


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


def _http(http: ScriptedHttp, tokens: StubTokens | None = None) -> TamsHttpClient:
    return TamsHttpClient(
        TamsHttpClientConfig(
            endpoint=ENDPOINT,
            token_url="https://auth.example.test/oauth2/token",
            client_id="client-id",
            client_secret="client-secret",
            scope="tams-api/read tams-api/write tams-api/delete",
        ),
        http_client=http,  # type: ignore[arg-type]
        token_provider=tokens or StubTokens("token-1"),
    )


def _flow_doc(**overrides: Any) -> dict[str, Any]:
    document = {
        "id": CUT_FLOW,
        "source_id": CUT_SOURCE,
        "format": "urn:x-nmos:format:multi",
        "container": "video/mp2t",
        "tags": {"medialake.asset_id": "asset-1"},
    }
    document.update(overrides)
    return document


def test_http_client_implements_the_write_protocol():
    assert isinstance(_http(ScriptedHttp()), TamsWriteClient)


@pytest.mark.parametrize(("status", "created"), [(201, True), (204, False)])
def test_put_flow_reports_created_or_replaced(status: int, created: bool):
    http = ScriptedHttp(_response(status=status))

    assert _http(http).put_flow(_flow_doc()) is created
    request = http.requests[0]
    assert (request.method, request.path) == ("PUT", f"/flows/{CUT_FLOW}")
    assert request.json_body["source_id"] == CUT_SOURCE


def test_put_tags_send_the_value_as_a_json_string():
    http = ScriptedHttp(_response(status=204), _response(status=204))
    client = _http(http)

    client.put_flow_tag(CUT_FLOW, "flow_status", "ingesting")
    client.put_source_tag(CUT_SOURCE, "medialake.role", "cut")

    assert [(r.method, r.path, r.json_body) for r in http.requests] == [
        ("PUT", f"/flows/{CUT_FLOW}/tags/flow_status", "ingesting"),
        ("PUT", f"/sources/{CUT_SOURCE}/tags/medialake.role", "cut"),
    ]


def test_tag_names_that_could_change_the_path_are_refused():
    with pytest.raises(ValueError, match="tag name"):
        _http(ScriptedHttp()).put_flow_tag(CUT_FLOW, "../sources", "x")


def test_post_segments_is_never_retried_while_a_put_is():
    http = ScriptedHttp(_response(status=201), _response(status=201))
    client = _http(http)
    ref = TamsSegmentRef(object_id="obj-1", timerange=TamsTimeRange.parse("[10:0_17:0)"))

    assert client.post_segments(CUT_FLOW, [ref]) == ()
    client.put_flow(_flow_doc())

    assert http.requests[0].retry_policy is RETRY_DISABLED
    assert http.requests[1].retry_policy is None


def test_post_segments_body_has_no_urls_or_object_timerange():
    http = ScriptedHttp(_response(status=201))
    ref = TamsSegmentRef(
        object_id="obj-1",
        timerange=TamsTimeRange.parse("[10:0_17:0)"),
        ts_offset=TamsTimestamp.parse("-5:500"),
        key_frame_count=1,
    )

    _http(http).post_segments(CUT_FLOW, [ref])

    assert http.requests[0].json_body == [
        {
            "object_id": "obj-1",
            "timerange": "[10:0_17:0)",
            "ts_offset": "-5:500",
            "key_frame_count": 1,
        }
    ]


def test_post_segments_returns_the_failures_of_a_bulk_200():
    http = ScriptedHttp(
        _response(
            {
                "failed_segments": [
                    {
                        "object_id": "obj-1",
                        "timerange": "[10:0_17:0)",
                        "error": {"type": "BadRequest", "summary": "MUST NOT overlap"},
                    }
                ]
            },
            status=200,
        )
    )
    ref = TamsSegmentRef(object_id="obj-1", timerange=TamsTimeRange.parse("[10:0_17:0)"))

    (failure,) = _http(http).post_segments(CUT_FLOW, [ref, ref])

    assert (failure.object_id, failure.timerange, failure.summary) == (
        "obj-1",
        "[10:0_17:0)",
        "MUST NOT overlap",
    )


def test_post_of_nothing_makes_no_request():
    http = ScriptedHttp()
    assert _http(http).post_segments(CUT_FLOW, []) == ()
    assert http.requests == []


def test_segment_read_sends_an_empty_accept_get_urls_and_needs_no_urls():
    http = ScriptedHttp(
        _response(
            [
                {
                    "object_id": "obj-1",
                    "timerange": "[10:0_17:0)",
                    "ts_offset": "3:0",
                    "get_urls": [],
                    "sample_offset": 0,
                    "sample_count": 210,
                }
            ],
            headers={"X-Paging-NextKey": "next-key"},
        )
    )

    page = _http(http).get_segment_refs(ORIGIN_FLOW, TamsTimeRange.parse("[0:0_100:0)"))

    params = http.requests[0].params
    assert params is not None and params["accept_get_urls"] == ""
    assert "presigned" not in params
    assert page.next_page == "next-key"
    (ref,) = page.items
    assert ref.to_json() == {
        "object_id": "obj-1",
        "timerange": "[10:0_17:0)",
        "ts_offset": "3:0",
        "sample_offset": 0,
        "sample_count": 210,
    }


def test_get_flow_document_returns_raw_json_with_codec_and_essence():
    document = {
        "id": ORIGIN_FLOW,
        "source_id": ORIGIN_SOURCE,
        "format": "urn:x-nmos:format:video",
        "codec": "video/h264",
        "essence_parameters": {"frame_width": 1920, "frame_height": 1080},
    }
    http = ScriptedHttp(_response(document))

    assert _http(http).get_flow_document(ORIGIN_FLOW) == document


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (_response(status=204), None),
        (
            _response({"id": REQUEST_ID, "flow_id": CUT_FLOW, "status": "created"}, status=202),
            REQUEST_ID,
        ),
    ],
)
def test_delete_flow_answers_none_or_the_delete_request(response: HttpResponse, expected):
    http = ScriptedHttp(response)
    assert _http(http).delete_flow(CUT_FLOW) == expected
    assert http.requests[0].method == "DELETE"


def test_get_delete_request_parses_status():
    http = ScriptedHttp(_response({"id": REQUEST_ID, "flow_id": CUT_FLOW, "status": "done"}))

    request = _http(http).get_delete_request(REQUEST_ID)

    assert request is not None and request.status is TamsDeleteRequestStatus.DONE
    assert http.requests[0].path == f"/flow-delete-requests/{REQUEST_ID}"


def test_a_401_on_a_write_refreshes_the_token_once():
    tokens = StubTokens("old-token", "new-token")
    http = ScriptedHttp(
        HttpUnauthorizedError(message="expired", upstream_status_code=401),
        _response(status=201),
    )

    assert _http(http, tokens).put_flow(_flow_doc()) is True
    assert tokens.invalidated == ["old-token"]
    assert http.requests[1].headers["Authorization"] == "Bearer new-token"


# -- fake store rules ----------------------------------------------------------------


def _segment(object_id: str, start: int, end: int, flow_id: str = ORIGIN_FLOW) -> TamsSegment:
    return TamsSegment(
        flow_id=flow_id,
        object_id=object_id,
        timerange=TamsTimeRange.parse(f"[{start}:0_{end}:0)"),
        media_url=f"https://media.example.test/{object_id}",
        ts_offset=TamsTimestamp.parse("100:0"),
    )


def _store() -> FakeTamsClient:
    return FakeTamsClient(
        sources=[TamsSource(id=ORIGIN_SOURCE, format="urn:x-nmos:format:multi")],
        flows=[
            TamsFlow(
                id=ORIGIN_FLOW,
                source_id=ORIGIN_SOURCE,
                format="urn:x-nmos:format:multi",
                container="video/mp2t",
            )
        ],
        segments=[_segment("obj-1", 0, 7), _segment("obj-2", 7, 14)],
    )


def _ref(object_id: str, start: int, end: int) -> TamsSegmentRef:
    return TamsSegmentRef(
        object_id=object_id,
        timerange=TamsTimeRange.parse(f"[{start}:0_{end}:0)"),
        ts_offset=TamsTimestamp.parse("100:0"),
    )


def test_fake_implements_the_write_protocol():
    assert isinstance(_store(), TamsWriteClient)


def test_fake_put_flow_creates_then_replaces():
    store = _store()

    assert store.put_flow(_flow_doc()) is True
    assert store.put_flow(_flow_doc(label="renamed")) is False


def test_fake_flow_put_creates_its_source_with_the_flow_tags():
    store = _store()
    store.put_flow(_flow_doc(label="2026-11-06 04:00", description="Media Lake cut of tams1"))

    source = store.get_source(CUT_SOURCE)

    assert source is not None
    assert source.label == "2026-11-06 04:00"
    assert source.tags["medialake.asset_id"] == "asset-1"


def test_fake_refuses_a_format_change():
    store = _store()
    store.put_flow(_flow_doc())

    with pytest.raises(HttpBadRequestError):
        store.put_flow(
            _flow_doc(
                format="urn:x-nmos:format:video",
                codec="video/h264",
                essence_parameters={"frame_width": 1},
            )
        )


def test_fake_requires_collection_members_to_exist_first():
    store = _store()
    member = {
        "id": MEMBER_FLOW,
        "source_id": MEMBER_SOURCE,
        "format": "urn:x-nmos:format:video",
        "codec": "video/h264",
        "essence_parameters": {"frame_width": 1920},
    }
    collector = _flow_doc(flow_collection=[{"id": MEMBER_FLOW, "role": "video"}])

    with pytest.raises(HttpBadRequestError):
        store.put_flow(collector)
    store.put_flow(member)
    store.put_flow(collector)

    assert store.get_flow(MEMBER_FLOW).collected_by == (CUT_FLOW,)
    assert store.get_source(CUT_SOURCE).collected_source_ids == frozenset({MEMBER_SOURCE})


def test_fake_accepts_reuse_of_an_existing_object():
    store = _store()
    store.put_flow(_flow_doc())

    assert store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7), _ref("obj-2", 7, 14)]) == ()
    latest = store.get_latest_segment(CUT_FLOW)
    assert latest is not None and latest.object_id == "obj-2"
    assert latest.ts_offset == TamsTimestamp.parse("100:0")


@pytest.mark.parametrize(
    "extra",
    [
        {"get_urls": [{"url": "https://example.test/x"}]},
        {"object_timerange": "[0:0_7:0)"},
    ],
)
def test_fake_refuses_urls_or_object_timerange_on_reuse(extra: dict[str, Any]):
    store = _store()
    store.put_flow(_flow_doc())

    (failure,) = store.post_segment_documents(
        CUT_FLOW, [{"object_id": "obj-1", "timerange": "[0:0_7:0)", **extra}]
    )

    assert failure.object_id == "obj-1"


def test_fake_overlap_is_a_bulk_200_failure_not_a_duplicate():
    store = _store()
    store.put_flow(_flow_doc())
    store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7)])

    failures = store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7), _ref("obj-2", 7, 14)])

    assert [f.object_id for f in failures] == ["obj-1"]
    assert "overlap" in failures[0].summary
    assert len(store.get_segments(CUT_FLOW, timerange=TamsTimeRange.eternity())) == 2


def test_fake_refuses_segments_on_a_flow_without_container():
    store = _store()
    store.put_flow(_flow_doc(container=None))

    with pytest.raises(HttpBadRequestError):
        store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7)])


def test_fake_refuses_writes_to_a_read_only_flow():
    store = _store()
    store.put_flow(_flow_doc())
    store.mark_flow_read_only(CUT_FLOW)

    with pytest.raises(HttpUnauthorizedError):
        store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7)])


def test_fake_segment_refs_page_in_timeline_order():
    store = _store()

    first = store.get_segment_refs(ORIGIN_FLOW, TamsTimeRange.eternity(), limit=1)
    second = store.get_segment_refs(ORIGIN_FLOW, TamsTimeRange.eternity(), page=first.next_page)

    assert [r.object_id for r in first.items + second.items] == ["obj-1", "obj-2"]
    assert second.next_page is None


def test_fake_delete_keeps_objects_still_referenced_by_the_origin():
    store = _store()
    store.put_flow(_flow_doc())
    store.post_segments(CUT_FLOW, [_ref("obj-1", 0, 7)])

    request_id = store.delete_flow(CUT_FLOW)
    assert request_id is not None
    assert store.get_delete_request(request_id).status is TamsDeleteRequestStatus.CREATED
    store.complete_delete_requests()

    assert store.get_delete_request(request_id).status is TamsDeleteRequestStatus.DONE
    assert store.get_flow(CUT_FLOW) is None
    assert store.get_source(CUT_SOURCE) is None
    assert store.referenced_by_flows("obj-1") == (ORIGIN_FLOW,)
    assert len(store.get_segments(ORIGIN_FLOW, timerange=TamsTimeRange.eternity())) == 2


def test_fake_deletes_an_empty_flow_at_once():
    store = _store()
    store.put_flow(_flow_doc())

    assert store.delete_flow(CUT_FLOW) is None
    assert store.get_flow(CUT_FLOW) is None
    assert store.delete_flow(CUT_FLOW) is None


def test_fake_read_only_store_answers_405():
    store = _store()
    store.refuse_writes_with = 405

    with pytest.raises(Exception) as excinfo:
        store.put_flow(_flow_doc())
    assert getattr(excinfo.value, "upstream_status_code", None) == 405
