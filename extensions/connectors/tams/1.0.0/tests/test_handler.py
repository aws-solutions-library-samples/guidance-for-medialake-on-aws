"""The response envelope, its errors, presigned-only media and the store client cache."""

from __future__ import annotations

import json
from typing import Any

import pytest
from handler import CLIENT_TTL_SECONDS, Worker, answer, store_error
from shared_utilities.http_client import HttpResponse
from shared_utilities.http_exceptions import HttpTimeoutError, HttpUnauthorizedError
from shared_utilities.tams import TamsHttpClient, TamsTimestamp

from tests._store import CONFIG, MUX, PK, SOURCE, muxed_store, ns


class ScriptedHttp:
    """The shared HttpClient's surface, answering from a list."""

    def __init__(self, *responses: HttpResponse) -> None:
        self.responses = list(responses)

    def request(self, method: str, path: str, **_kwargs: Any) -> HttpResponse:
        return self.responses.pop(0)


class StaticTokens:
    def access_token(self) -> str:
        return "token"

    def invalidate(self, token: str) -> None:
        pass


def _json(payload: Any) -> HttpResponse:
    return HttpResponse(
        status_code=200, headers={}, body=json.dumps(payload), elapsed_ms=1, attempts=1
    )


def test_an_unknown_action_is_refused(make_worker):
    assert answer(make_worker(muxed_store()), {"action": "transcode"}) == {
        "ok": False,
        "error": {"status": 400, "code": "UNKNOWN_ACTION", "message": "unknown action 'transcode'"},
    }


@pytest.mark.parametrize("event", ([], "tick", None))
def test_a_payload_that_is_not_an_object_is_refused(make_worker, event):
    assert answer(make_worker(muxed_store()), event)["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("ref", (None, "", "../etc", "not-a-uuid", 7))
def test_a_source_ref_must_be_a_tams_source_id(make_worker, ref):
    result = answer(
        make_worker(muxed_store()),
        {"action": "read_range", "sourceRef": ref, "window": {"kind": "live"}},
    )

    assert result["error"]["status"] == 400
    assert result["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    ("window", "tracks"),
    (
        (None, None),
        ({"kind": "rewind"}, None),
        ({"kind": "live", "maxSegments": 0}, None),
        ({"kind": "live", "maxSegments": True}, None),
        ({"kind": "range", "start": "10", "end": "10"}, None),
        ({"kind": "range", "start": 10, "end": "20"}, None),
        ({"kind": "range", "start": "1:0", "end": "20"}, None),
        ({"kind": "live"}, ["subtitles"]),
        ({"kind": "live"}, []),
    ),
)
def test_a_bad_read_request_is_a_validation_error(make_worker, window, tracks):
    event = {"action": "read_range", "sourceRef": SOURCE, "window": window}
    if tracks is not None:
        event["tracks"] = tracks

    result = answer(make_worker(muxed_store()), event)

    assert result["error"]["status"] == 400, result
    assert result["error"]["code"] == "VALIDATION_ERROR"


def test_reading_a_source_the_store_does_not_have_is_404(make_worker):
    result = answer(
        make_worker(muxed_store()),
        {
            "action": "read_range",
            "sourceRef": "99999999-9999-4999-8999-999999999999",
            "window": {"kind": "live"},
        },
    )

    assert result["error"]["status"] == 404
    assert result["error"]["code"] == "SOURCE_NOT_FOUND"


def test_reading_a_source_without_media_is_409_waiting(make_worker):
    store = muxed_store(count=0)
    store.touch_flow(MUX, None)  # nothing has ever been written

    result = answer(
        make_worker(store),
        {"action": "read_range", "sourceRef": SOURCE, "window": {"kind": "live"}},
    )

    assert result["error"]["status"] == 409
    assert result["error"]["code"] == "WAITING_FOR_TAMS_MEDIA"


def test_a_range_with_no_media_is_404(make_worker):
    window = {"kind": "range", "start": str(ns(100)), "end": str(ns(200))}

    result = answer(
        make_worker(muxed_store()), {"action": "read_range", "sourceRef": SOURCE, "window": window}
    )

    assert result["error"] == {
        "status": 404,
        "code": "MEDIA_UNAVAILABLE",
        "message": "no media in the requested window",
    }


@pytest.mark.parametrize(
    "config",
    (
        None,
        "",
        "[]",
        "{",
        '{"integrationId": ""}',
        '{"integrationId": "i", "completeAfterSeconds": 5}',
    ),
)
def test_unusable_settings_are_a_misconfigured_connector(make_worker, config):
    result = answer(
        make_worker(muxed_store(), config=config),
        {"action": "read_range", "sourceRef": SOURCE, "window": {"kind": "live"}},
    )

    assert result["error"]["status"] == 500
    assert result["error"]["code"] == "CONNECTOR_MISCONFIGURED"


def test_only_presigned_segment_urls_are_served(make_worker):
    store = muxed_store(count=3)
    http = TamsHttpClient(
        _http_config(),
        http_client=ScriptedHttp(
            _json(
                [
                    {
                        "object_id": "obj-1",
                        "timerange": f"[{TamsTimestamp(ns(2))}_{TamsTimestamp(ns(3))})",
                        "get_urls": [
                            {
                                "url": "https://store-bucket.s3.example.test/obj-1",
                                "presigned": False,
                            }
                        ],
                    }
                ]
            )
        ),  # type: ignore[arg-type]
        token_provider=StaticTokens(),
    )
    store.get_segments = http.get_segments  # type: ignore[method-assign]

    result = answer(
        make_worker(store),
        {"action": "read_range", "sourceRef": SOURCE, "window": {"kind": "live", "maxSegments": 1}},
    )

    assert result["ok"] is False
    assert result["error"]["status"] == 502
    assert result["error"]["code"] == "STORE_RESPONSE_INVALID"
    assert "store-bucket" not in result["error"]["message"]


def _http_config():
    from tests._store import RecordingPlatform

    return RecordingPlatform().tams_config("int-1")


def test_store_failures_never_carry_the_store_url():
    timeout = HttpTimeoutError(
        "read timed out", endpoint="https://tams.example.test/8.1/flows/x", service_name="tams-api"
    )
    error = store_error(timeout)

    assert (error.status, error.code) == (504, "STORE_UNAVAILABLE")
    assert "tams.example.test" not in error.message


def test_the_store_client_is_resolved_once_per_ttl_and_dropped_on_refusal(table, platform):
    now = [1000.0]
    built: list[Any] = []

    def factory(config):
        built.append(config)
        return muxed_store()

    worker = Worker(
        table=table,
        pk=PK,
        connector_config=CONFIG,
        platform=platform,  # type: ignore[arg-type]
        client_factory=factory,
        client_cache={},
        clock=lambda: now[0],
    )
    settings = worker.settings()
    first, endpoint = worker.store(settings)

    assert worker.store(settings)[0] is first
    assert endpoint == "https://tams.example.test/8.1"
    assert platform.resolutions == 1

    now[0] += CLIENT_TTL_SECONDS
    assert worker.store(settings)[0] is not first
    assert platform.resolutions == 2

    def refused(*_args, **_kwargs):
        raise HttpUnauthorizedError("no", upstream_status_code=401, service_name="tams-api")

    client, _ = worker.store(settings)
    client.list_sources_page = refused  # type: ignore[method-assign]
    result = answer(worker, {"action": "list_available_sources"})

    assert result["error"]["code"] == "STORE_AUTH_FAILED"
    worker.store(settings)
    assert platform.resolutions == 3  # the refused client was not reused
