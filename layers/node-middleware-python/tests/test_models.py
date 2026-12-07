"""Tests for the node-middleware Models Service client (``ctx.models``).

Uses an injected ``request_fn`` + unsigned credentials so the suite needs
neither real AWS credentials nor the ``requests`` library.

"""

from __future__ import annotations

import hashlib
import json
from typing import ClassVar

import pytest
from node_middleware import ModelInvocationError, ModelsClient


class _FakeResponse:
    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


def _make_client(captured: dict, *, status: int = 200, body: dict | None = None) -> ModelsClient:
    def request_fn(method, url, *, data, headers, timeout):
        captured.update(method=method, url=url, data=data, headers=headers, timeout=timeout)
        return _FakeResponse(status, body if body is not None else {"data": {"ok": True}})

    return ModelsClient(
        base_url="https://api.example.com",
        tenant_id="tenant-1",
        correlation_id="corr-1",
        credentials_provider=lambda: None,  # unsigned — skip SigV4 in tests
        request_fn=request_fn,
    )


# ── _model_field mapping ────────────────────────────────────────────────


def test_model_field_alias_tagged() -> None:
    assert ModelsClient._model_field({"kind": "alias", "aliasId": "default-chat"}) == {
        "aliasId": "default-chat"
    }


def test_model_field_alias_inferred() -> None:
    assert ModelsClient._model_field({"aliasId": "x"}) == {"aliasId": "x"}


def test_model_field_provider_model() -> None:
    assert ModelsClient._model_field(
        {
            "kind": "providerModel",
            "providerId": "bedrock",
            "providerModelId": "m",
            "region": "us-east-1",
        },
    ) == {"providerId": "bedrock", "providerModelId": "m", "region": "us-east-1"}


def test_model_field_provider_model_no_region() -> None:
    assert ModelsClient._model_field({"providerId": "bedrock", "providerModelId": "m"}) == {
        "providerId": "bedrock",
        "providerModelId": "m",
    }


def test_model_field_string() -> None:
    assert (
        ModelsClient._model_field("bedrock/amazon.nova-canvas-v1:0")
        == "bedrock/amazon.nova-canvas-v1:0"
    )


def test_model_field_invalid_shape() -> None:
    with pytest.raises(ModelInvocationError):
        ModelsClient._model_field({"foo": "bar"})


# ── invoke / generate_image / errors ────────────────────────────────────


def test_invoke_posts_and_unwraps_data_envelope() -> None:
    captured: dict = {}
    client = _make_client(captured, body={"data": {"output": {"messages": []}}, "meta": {}})

    out = client.invoke(
        {"kind": "alias", "aliasId": "default-chat"},
        {"messages": [{"role": "user", "content": "hi"}]},
    )

    assert out == {"output": {"messages": []}}
    assert captured["url"].endswith("/v1/models/invoke")
    sent = json.loads(captured["data"])
    assert sent["model"] == {"aliasId": "default-chat"}
    assert captured["headers"]["X-Tenant-Id"] == "tenant-1"
    assert captured["headers"]["X-Correlation-Id"] == "corr-1"


def test_invoke_is_synchronous_by_default() -> None:
    """No `async` key unless asked — the flag's absence is what keeps every
    existing caller on the inline path."""
    captured: dict = {}
    client = _make_client(captured, body={"data": {"output": {}}, "meta": {}})
    client.invoke("default-chat", {"messages": []})
    assert "async" not in json.loads(captured["data"])


def test_invoke_async_sends_the_body_flag_and_returns_the_job() -> None:
    """`async_=True` rides the body (matching /embed) and hands back the 202
    job descriptor for wait-for-async-job."""
    captured: dict = {}
    client = _make_client(
        captured,
        body={
            "data": {"jobId": "j-1", "status": "queued", "statusUrl": "/v1/models/jobs/j-1"},
            "meta": {},
        },
    )

    out = client.invoke(
        "audio-separation-default",
        {"audioUri": "s3://b/normalized.wav"},
        mode="audio-separate",
        async_=True,
    )

    sent = json.loads(captured["data"])
    assert sent["async"] is True
    assert sent["mode"] == "audio-separate"
    assert out["jobId"] == "j-1"


def test_invoke_refuses_stream_plus_async() -> None:
    """Refused client-side for the same reason the service 422s it: one of the
    two silently costs the whole job window."""
    client = _make_client({}, body={"data": {}, "meta": {}})
    with pytest.raises(ValueError, match="stream cannot be combined with async_"):
        client.invoke("m", {}, stream=True, async_=True)


def test_generate_image_returns_job() -> None:
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "j1", "status": "queued"}})

    out = client.generate_image(
        {"providerId": "bedrock", "providerModelId": "amazon.nova-canvas-v1:0"},
        "a cat in space",
        config={"size": "1024x1024"},
    )

    assert out["jobId"] == "j1"
    assert captured["url"].endswith("/v1/models/generate/image")
    sent = json.loads(captured["data"])
    assert sent["input"]["prompt"] == "a cat in space"
    assert sent["input"]["config"] == {"size": "1024x1024"}
    assert sent["model"] == {"providerId": "bedrock", "providerModelId": "amazon.nova-canvas-v1:0"}


def test_generate_image_sends_a_source_image_and_options() -> None:
    """Image-to-image: the source image and model options ride in ``input``."""
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "j2", "status": "queued"}})
    client.generate_image(
        "flux",
        "the same scene at night",
        image={"kind": "asset", "assetId": "a-1"},
        options={"strength": 0.6},
    )
    sent = json.loads(captured["data"])
    assert sent["input"]["image"] == {"kind": "asset", "assetId": "a-1"}
    assert sent["input"]["options"] == {"strength": 0.6}


def test_generate_image_without_a_source_sends_neither() -> None:
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "j3", "status": "queued"}})
    client.generate_image("flux", "a cat")
    sent = json.loads(captured["data"])
    assert "image" not in sent["input"] and "options" not in sent["input"]


def test_generate_image_returns_job_then_get_job_polls() -> None:
    """generate_image submits a job; get_job issues a GET and unwraps data."""
    captured: dict = {}
    client = _make_client(
        captured,
        body={"data": {"jobId": "j1", "status": "succeeded", "mediaOutputs": [{"base64": "QUJD"}]}},
    )

    out = client.get_job("j1")

    assert out["status"] == "succeeded"
    assert out["mediaOutputs"][0]["base64"] == "QUJD"
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/v1/models/jobs/j1")
    # GET carries no JSON body but still sends the tenant/correlation headers.
    assert captured["data"] == ""
    assert captured["headers"]["X-Tenant-Id"] == "tenant-1"
    assert captured["headers"]["X-Correlation-Id"] == "corr-1"


def test_get_job_empty_id_raises() -> None:
    client = _make_client({})
    with pytest.raises(ModelInvocationError):
        client.get_job("")


# ---------------------------------------------------------------------------
# Asynchronous transcription — the SAME /invoke endpoint, with async=true
# ---------------------------------------------------------------------------
#
# There is no dedicated submit/read pair any more. `POST /v1/models/transcribe`
# and `GET /v1/models/transcribe/{id}` were retired so that `/invoke` is the only
# invocation entry point and `async` is purely a transport choice; a batch job is
# read back from the ordinary job store with `get_job`.


def test_transcribe_async_posts_to_invoke_and_returns_a_job_id() -> None:
    """A batch provider reads the object from S3, so the s3:// URI alone is enough.

    A presigned HTTPS URL is useless to Amazon Transcribe, and requiring one
    alongside would mint a credential nobody uses — with an expiry attached to a
    job that may sit queued.
    """
    captured: dict = {}
    client = _make_client(
        captured,
        body={
            "data": {
                "jobId": "0123456789abcdef0123456789abcdef",
                "status": "queued",
                "statusUrl": "/v1/models/jobs/0123456789abcdef0123456789abcdef",
            }
        },
    )

    out = client.transcribe(
        {"kind": "providerModel", "providerId": "aws-transcribe", "providerModelId": "batch"},
        audio_s3_uri="s3://bucket/tenant/default/proxy.mp3",
        language="en-US",
        async_=True,
    )

    assert out["status"] == "queued"
    assert out["jobId"]
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/v1/models/invoke")
    sent = json.loads(captured["data"])
    assert sent["async"] is True
    assert sent["mode"] == "audio-transcribe"
    assert sent["input"]["audioS3Uri"] == "s3://bucket/tenant/default/proxy.mp3"
    assert sent["input"]["language"] == "en-US"
    # No presigned URL was invented for a transport that cannot use one.
    assert "audioUrl" not in sent["input"]
    assert sent["model"] == {"providerId": "aws-transcribe", "providerModelId": "batch"}


def test_transcribe_accepts_an_s3_uri_without_a_url() -> None:
    """Either locator is enough; requiring both is what broke the batch path."""
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "j1", "status": "queued"}})

    client.transcribe("aws-transcribe/batch", audio_s3_uri="s3://bucket/a.mp3", async_=True)

    sent = json.loads(captured["data"])
    assert sent["input"]["audioS3Uri"] == "s3://bucket/a.mp3"


def test_transcribe_requires_at_least_one_locator() -> None:
    client = _make_client({})
    with pytest.raises(ModelInvocationError):
        client.transcribe("aws-transcribe/batch")


def test_get_job_reads_a_queued_transcription_result() -> None:
    """A batch transcription is read from the ordinary job store.

    The transcription envelope sits under ``result`` in exactly the shape the
    inline path returns, so one downstream node serves both transports.
    """
    captured: dict = {}
    client = _make_client(
        captured,
        body={
            "data": {
                "jobId": "j1",
                "status": "succeeded",
                "result": {
                    "output": {
                        "text": "Northwind reports growth.",
                        "language": "en-US",
                        "segments": [
                            {
                                "timeRange": {
                                    "startTime": {"value": 0.0, "rate": 1},
                                    "duration": {"value": 1.6, "rate": 1},
                                },
                                "text": "Northwind reports growth.",
                                "speaker": "spk_0",
                                "confidence": 0.91,
                            }
                        ],
                    }
                },
            }
        },
    )

    out = client.get_job("j1")

    assert captured["method"] == "GET"
    assert captured["url"].endswith("/v1/models/jobs/j1")
    assert captured["data"] == ""
    assert out["status"] == "succeeded"
    # Same segment shape as the synchronous path — duration, never an end time.
    seg = out["result"]["output"]["segments"][0]
    assert seg["timeRange"]["duration"]["value"] == 1.6
    assert "endTime" not in seg["timeRange"]


def test_the_retired_transcription_methods_are_gone() -> None:
    """Guards the consolidation itself.

    Re-adding either method would quietly restore a second way to invoke a model,
    which is the thing the single-endpoint refactor removed.
    """
    assert not hasattr(ModelsClient, "start_transcription")
    assert not hasattr(ModelsClient, "get_transcription")


def test_error_response_raises_typed_error() -> None:
    captured: dict = {}
    client = _make_client(
        captured, status=403, body={"error": {"code": "MODEL_NOT_ALLOWED", "message": "nope"}}
    )

    with pytest.raises(ModelInvocationError) as ei:
        client.invoke({"aliasId": "x"}, {"messages": []})

    assert ei.value.code == "MODEL_NOT_ALLOWED"
    assert ei.value.status_code == 403


def test_missing_base_url_raises() -> None:
    client = ModelsClient(
        base_url="",
        tenant_id="t",
        correlation_id="c",
        credentials_provider=lambda: None,
        request_fn=lambda *a, **k: None,
    )
    with pytest.raises(ModelInvocationError):
        client.invoke({"aliasId": "x"}, {"messages": []})


# ── transcribe ──────────────────────────────────────────────────────────


_WIZPER_BODY = {
    "data": {
        "output": {
            "text": "Hello world.",
            "language": "en",
            "segments": [
                {
                    "timeRange": {
                        "startTime": {"value": 0.7, "rate": 1},
                        "duration": {"value": 2.3, "rate": 1},
                    },
                    "text": "Hello world.",
                    "speaker": None,
                    "confidence": None,
                }
            ],
        },
        "usage": {"inputTokens": 0, "outputTokens": 0},
    }
}


def test_transcribe_posts_audio_transcribe_mode() -> None:
    captured: dict = {}
    client = _make_client(captured, body=_WIZPER_BODY)

    client.transcribe(
        {"kind": "providerModel", "providerId": "fal", "providerModelId": "fal-ai/wizper"},
        "https://example.com/proxy.mp3?X-Amz-Signature=abc",
    )

    assert captured["method"] == "POST"
    assert captured["url"].endswith("/v1/models/invoke")
    body = json.loads(captured["data"])
    assert body["mode"] == "audio-transcribe"
    assert body["model"] == {"providerId": "fal", "providerModelId": "fal-ai/wizper"}
    assert body["input"] == {"audioUrl": "https://example.com/proxy.mp3?X-Amz-Signature=abc"}


def test_transcribe_returns_otio_segments_unwrapped() -> None:
    out = _make_client({}, body=_WIZPER_BODY).transcribe("default-transcribe", "https://x/a.mp3")

    assert out["output"]["text"] == "Hello world."
    seg = out["output"]["segments"][0]
    # OTIO: start_time + duration, never an end. (The REST wire spells the
    # member `startTime`; the Asset Service domain spells it `start_time`.)
    assert seg["timeRange"]["startTime"] == {"value": 0.7, "rate": 1}
    assert seg["timeRange"]["duration"] == {"value": 2.3, "rate": 1}
    assert "end" not in seg["timeRange"]


def test_transcribe_forwards_language_and_translate() -> None:
    captured: dict = {}
    _make_client(captured, body=_WIZPER_BODY).transcribe(
        "default-transcribe", "https://x/a.mp3", language="fr", translate=True
    )
    body = json.loads(captured["data"])
    assert body["input"]["language"] == "fr"
    assert body["input"]["translate"] is True


def test_transcribe_omits_optional_fields_when_unset() -> None:
    captured: dict = {}
    _make_client(captured, body=_WIZPER_BODY).transcribe("default-transcribe", "https://x/a.mp3")
    body = json.loads(captured["data"])
    assert "language" not in body["input"]
    assert "translate" not in body["input"]


def test_transcribe_rejects_a_request_with_no_audio_locator() -> None:
    """Either locator will do, but one of them is required.

    ``audio_url`` alone stopped being mandatory when batch transcription moved onto
    this method: Amazon Transcribe reads the S3 object itself and has no use for a
    presigned URL.
    """
    with pytest.raises(
        ModelInvocationError, match="one of audio_url or audio_s3_uri must be given"
    ):
        _make_client({}).transcribe("default-transcribe", "")


def test_transcribe_can_queue_the_job_instead_of_running_it_inline() -> None:
    """Required for a slow model, not an optimisation.

    API Gateway terminates a connection at 29 seconds, so a model that needs longer
    cannot be reached inline at all. Measured: whisper-small-onnx decodes at RTF ~0.25
    on its arm64 Lambda, so two minutes of audio takes ~30 s and the inline call dies
    with `Sandbox.Timedout` — an error that names nothing about the cause. Without this
    parameter `transcribe()` could only ever go inline, which made the local ASR model
    unreachable through the client every node uses.
    """
    captured: dict = {}
    _make_client(captured, body=_WIZPER_BODY).transcribe(
        "default-transcribe", "https://x/a.mp3", async_=True
    )
    body = json.loads(captured["data"])
    assert body["async"] is True
    # Still the same mode: async is a delivery choice, not a different operation.
    assert body["mode"] == "audio-transcribe"


def test_transcribe_omits_the_async_flag_when_inline() -> None:
    """An inline call must send the byte-identical body it sent before this parameter
    existed — every shipped transcription node takes that path and none of them should
    change request shape to buy a capability they do not use."""
    captured: dict = {}
    _make_client(captured, body=_WIZPER_BODY).transcribe("default-transcribe", "https://x/a.mp3")
    assert "async" not in json.loads(captured["data"])


def test_transcribe_surfaces_service_errors() -> None:
    client = _make_client(
        {},
        status=503,
        body={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "fal is locked"}},
    )
    with pytest.raises(ModelInvocationError) as exc:
        client.transcribe("default-transcribe", "https://x/a.mp3")
    assert exc.value.code == "PROVIDER_UNAVAILABLE"
    assert exc.value.status_code == 503


class TestCallerContext:
    """Per-node attribution.

    ``X-Source-Service: pipeline-node`` alone cannot distinguish one node from
    another, so per-node and per-pipeline spend was unattributable. These pin
    that every verb carries the node's ids — attached once in ``_post`` so a new
    verb cannot ship unattributed by omission — and that the snake_case node
    context is translated to the camelCase the API expects.
    """

    CTX: ClassVar[dict[str, str]] = {
        "pipeline_id": "p-1",
        "node_id": "n-1",
        "execution_id": "e-1",
    }
    EXPECTED: ClassVar[dict[str, str]] = {
        "pipelineId": "p-1",
        "nodeId": "n-1",
        "executionId": "e-1",
    }

    def _client(self, caller_context, calls):
        def request_fn(method, url, *, data, headers, timeout):
            calls.append({"url": url, "body": json.loads(data) if data else None})

            class Resp:
                status_code = 200

                @staticmethod
                def json():
                    return {"data": {}}

            return Resp()

        return ModelsClient(
            base_url="https://api.example.com",
            tenant_id="t-1",
            correlation_id="c-1",
            caller_context=caller_context,
            credentials_provider=lambda: None,
            request_fn=request_fn,
        )

    def test_invoke_carries_the_node_ids(self):
        calls: list = []
        self._client(self.CTX, calls).invoke("default-chat", {"messages": []})
        assert calls[0]["body"]["callerContext"] == self.EXPECTED

    def test_the_node_run_id_crosses_the_wire_as_node_run_id(self):
        """E-3: the step-level id the Pipelines model-cost ledger joins on."""
        calls: list = []
        self._client({**self.CTX, "node_run_id": "run-7"}, calls).invoke(
            "default-chat", {"messages": []}
        )
        assert calls[0]["body"]["callerContext"] == {**self.EXPECTED, "nodeRunId": "run-7"}

    def test_snake_case_context_becomes_camel_case_over_the_wire(self):
        """Business fields are snake_case internally, camelCase over the API."""
        calls: list = []
        self._client(self.CTX, calls).invoke("default-chat", {"messages": []})
        assert "pipeline_id" not in calls[0]["body"]["callerContext"]

    def test_every_verb_carries_it(self):
        calls: list = []
        client = self._client(self.CTX, calls)
        client.invoke("default-chat", {"messages": []})
        client.embed("default-embed", [{"text": "x"}])
        assert len(calls) == 2
        for call in calls:
            assert call["body"]["callerContext"] == self.EXPECTED

    def test_no_context_configured_sends_nothing(self):
        """Backward compatible: a client built without ids behaves as before."""
        calls: list = []
        self._client(None, calls).invoke("default-chat", {"messages": []})
        assert "callerContext" not in calls[0]["body"]

    def test_empty_ids_are_omitted_rather_than_sent_blank(self):
        calls: list = []
        self._client({"pipeline_id": "p-1", "node_id": "", "execution_id": None}, calls).invoke(
            "default-chat", {"messages": []}
        )
        assert calls[0]["body"]["callerContext"] == {"pipelineId": "p-1"}

    def test_all_ids_empty_sends_nothing(self):
        calls: list = []
        self._client({"pipeline_id": "", "node_id": ""}, calls).invoke(
            "default-chat", {"messages": []}
        )
        assert "callerContext" not in calls[0]["body"]

    def test_camel_case_input_is_accepted_too(self):
        """Tolerated so a caller passing API-shaped keys is not silently dropped."""
        calls: list = []
        self._client({"pipelineId": "p-9"}, calls).invoke("default-chat", {"messages": []})
        assert calls[0]["body"]["callerContext"] == {"pipelineId": "p-9"}


class TestGetJobResolvesASpilledResult:
    """A job result over ~400 KB comes back as a presigned ref, not inline.

    ``models/infra/job-payload-store.ts`` spills any large job payload to S3 and answers
    with ``resultRef: {url, expiresAt, sizeBytes}`` and NO ``result``. Every consumer that
    reads ``result`` directly then sees nothing on a SUCCEEDED job — which is not a
    hypothetical: a 20-minute asset produced 777 KB of speaker embeddings and
    ``voice-embed`` failed with "voiceprint job … succeeded without an items list
    (result keys: [])".

    Resolving it in the client fixes it for every consumer at once, including the ones
    that have not reached their own threshold yet — a long enough transcript spills the
    same way. These tests pin that, and pin the three ways it must NOT misbehave.
    """

    def _client(self, calls: list[dict], responses: list[_FakeResponse]) -> ModelsClient:
        queue = list(responses)

        def request_fn(method, url, *, data, headers, timeout):
            calls.append({"method": method, "url": url, "headers": dict(headers or {})})
            return queue.pop(0)

        return ModelsClient(
            base_url="https://api.example.com",
            tenant_id="tenant-1",
            correlation_id="corr-1",
            credentials_provider=lambda: None,
            request_fn=request_fn,
        )

    def test_the_referenced_result_is_inlined(self) -> None:
        calls: list[dict] = []
        client = self._client(
            calls,
            [
                _FakeResponse(
                    200,
                    {
                        "data": {
                            "jobId": "j1",
                            "status": "succeeded",
                            "resultRef": {
                                "url": "https://s3.example.com/spill?sig=abc",
                                "sizeBytes": 777404,
                            },
                        }
                    },
                ),
                _FakeResponse(200, {"items": [{"embedding": [0.1, 0.2]}]}),
            ],
        )

        out = client.get_job("j1")

        assert out["result"] == {"items": [{"embedding": [0.1, 0.2]}]}
        assert out["status"] == "succeeded"
        assert out["resultRef"]["sizeBytes"] == 777404, "the ref is left in place as evidence"
        assert len(calls) == 2
        assert calls[1]["url"] == "https://s3.example.com/spill?sig=abc"

    def test_the_presigned_fetch_is_unsigned(self) -> None:
        """S3 rejects a request carrying two auth mechanisms.

        A presigned URL already carries its credentials in the query string, so sending
        the Models Service's SigV4 headers with it fails the request outright.
        """
        calls: list[dict] = []
        client = self._client(
            calls,
            [
                _FakeResponse(
                    200,
                    {
                        "data": {
                            "jobId": "j1",
                            "status": "succeeded",
                            "resultRef": {"url": "https://s3.example.com/spill"},
                        }
                    },
                ),
                _FakeResponse(200, {"items": []}),
            ],
        )

        client.get_job("j1")

        assert calls[1]["headers"] == {}, (
            "the spill fetch must carry no Authorization, tenant or correlation headers: "
            f"{calls[1]['headers']}"
        )

    def test_an_inline_result_is_never_refetched(self) -> None:
        calls: list[dict] = []
        client = self._client(
            calls,
            [
                _FakeResponse(
                    200,
                    {
                        "data": {
                            "jobId": "j1",
                            "status": "succeeded",
                            "result": {"items": [1]},
                            "resultRef": {"url": "https://s3.example.com/stale"},
                        }
                    },
                )
            ],
        )

        out = client.get_job("j1")

        assert out["result"] == {"items": [1]}
        assert len(calls) == 1, "an inline result wins; the ref is not followed"

    def test_a_failed_download_leaves_the_job_readable(self) -> None:
        """Best-effort: the caller still learns the job's real status.

        Replacing a missing result with a download error would hide the status the caller
        needs, and the caller already has something to say about a result it cannot read.
        """
        calls: list[dict] = []
        client = self._client(
            calls,
            [
                _FakeResponse(
                    200,
                    {
                        "data": {
                            "jobId": "j1",
                            "status": "succeeded",
                            "resultRef": {"url": "https://s3.example.com/expired"},
                        }
                    },
                ),
                _FakeResponse(403, {"message": "expired"}),
            ],
        )

        out = client.get_job("j1")

        assert out["status"] == "succeeded"
        assert out.get("result") is None
        assert out["resultRef"]["url"] == "https://s3.example.com/expired"

    def test_a_non_https_ref_is_not_followed(self) -> None:
        """A ref that is not an https URL is not something to go and fetch."""
        calls: list[dict] = []
        client = self._client(
            calls,
            [
                _FakeResponse(
                    200,
                    {
                        "data": {
                            "jobId": "j1",
                            "status": "succeeded",
                            "resultRef": {"url": "s3://bucket/key"},
                        }
                    },
                )
            ],
        )

        out = client.get_job("j1")

        assert out.get("result") is None
        assert len(calls) == 1

    def test_a_job_with_neither_result_nor_ref_is_untouched(self) -> None:
        calls: list[dict] = []
        client = self._client(
            calls, [_FakeResponse(200, {"data": {"jobId": "j1", "status": "running"}})]
        )

        out = client.get_job("j1")

        assert out == {"jobId": "j1", "status": "running"}
        assert len(calls) == 1


class TestTheIdempotencyKeySeparatesMapIterations:
    """Two iterations of a fanned-out node must NOT present the same key.

    Found in production, not by reading: an 11-window transcription fan-out returned 11
    byte-identical chunk outputs, every one carrying job 84f5a9f0cf76 and window 2's cues,
    while their inputs were 11 different windows. The run reported SUCCESS with a transcript
    that was one window repeated eleven times, and the failure only surfaced two nodes later
    when the aligner refused a span whose transcript was nine times longer than its audio.

    Cause: the key is ``sha256(execution_id:node_id:chunk_index:call_index)``, and before
    ``chunk_index`` was in it every iteration agreed on all three remaining parts — same
    execution, same node, and ``call_index`` restarting at 0 in each iteration's own fresh
    Lambda. The Models Service deduplicated them exactly as designed.

    The tension these tests hold in place: the key must DIFFER across iterations and stay
    IDENTICAL across a retry of the same iteration, because rejoining an in-flight job is the
    whole reason it exists.
    """

    def _key(self, *, chunk_index: str | None, calls: int = 1) -> list[str]:
        captured: list[dict] = []

        def request_fn(method, url, *, data, headers, timeout):
            captured.append(dict(headers or {}))
            return _FakeResponse(200, {"data": {"ok": True}})

        context = {"execution_id": "exec-1", "node_id": "transcribe-window"}
        if chunk_index is not None:
            context["chunk_index"] = chunk_index
        client = ModelsClient(
            base_url="https://api.example.com",
            tenant_id="t-1",
            correlation_id="c-1",
            credentials_provider=lambda: None,
            request_fn=request_fn,
            caller_context=context,
        )
        for _ in range(calls):
            client.get_job("j1")
        header = next(
            (
                h
                for h in ("Idempotency-Key", "X-Idempotency-Key", "idempotency-key")
                if h in captured[0]
            ),
            None,
        )
        assert header is not None, f"no idempotency header sent; headers were {sorted(captured[0])}"
        return [h[header] for h in captured]

    def test_two_iterations_of_the_same_node_get_different_keys(self) -> None:
        first = self._key(chunk_index="0")[0]
        second = self._key(chunk_index="1")[0]
        assert first != second, (
            "iteration 0 and iteration 1 presented the same idempotency key, so the Models "
            "Service will hand the second iteration the first one's job"
        )

    def test_eleven_iterations_are_all_distinct(self) -> None:
        keys = [self._key(chunk_index=str(i))[0] for i in range(11)]
        assert len(set(keys)) == 11, f"only {len(set(keys))} distinct keys for 11 iterations"

    def test_the_same_iteration_retried_presents_the_same_key(self) -> None:
        """The property that must survive the fix — a retry has to rejoin, not re-bill."""
        assert self._key(chunk_index="3")[0] == self._key(chunk_index="3")[0]

    def test_two_calls_within_one_iteration_still_differ(self) -> None:
        """``call_index`` keeps a node's own two deliberate calls apart."""
        keys = self._key(chunk_index="0", calls=2)
        assert keys[0] != keys[1]

    def test_a_node_outside_a_map_is_unaffected(self) -> None:
        """No chunk index and an empty one must agree, so non-Map keys do not change."""
        assert self._key(chunk_index=None)[0] == self._key(chunk_index="")[0]

    def test_chunk_zero_is_not_treated_as_absent(self) -> None:
        """`0` is falsy. If it collapsed to '' the FIRST iteration would collide with the
        non-Map key, which is the one iteration whose job the others were being given."""
        assert self._key(chunk_index="0")[0] != self._key(chunk_index=None)[0]


# ── decide() ──────────────────────────────────────────────────────────────


def test_decide_posts_questions_state_and_images() -> None:
    captured: dict = {}
    client = _make_client(
        captured,
        body={"data": {"answers": {"domain": {"type": "choice", "choice": "news"}}}},
    )
    questions = {
        "domain": {
            "type": "choice",
            "instructions": "What kind of content is this?",
            "criteria": {"news": "presenters, tickers", "music": "a performance"},
        }
    }
    result = client.decide(
        {
            "kind": "providerModel",
            "providerId": "internal",
            "providerModelId": "strands-decider-2b-v21-onnx-q8",
        },
        questions,
        state="batch A; frames at 57s, 199s",
        images=["s3://derived/tenant/tenant-1/assets/a/representations/r/v1/f.jpg"],
        metadata={"batch": "A"},
    )
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/v1/models/decide")
    body = json.loads(captured["data"])
    assert body["questions"] == questions
    assert body["state"] == "batch A; frames at 57s, 199s"
    assert body["images"] == ["s3://derived/tenant/tenant-1/assets/a/representations/r/v1/f.jpg"]
    assert body["metadata"] == {"batch": "A"}
    assert body["model"] == {
        "providerId": "internal",
        "providerModelId": "strands-decider-2b-v21-onnx-q8",
    }
    assert result["answers"]["domain"]["choice"] == "news"


def test_decide_omits_empty_optional_fields() -> None:
    captured: dict = {}
    client = _make_client(captured)
    client.decide({"aliasId": "decider"}, {"q": {"type": "noul", "instructions": "Live?"}})
    body = json.loads(captured["data"])
    assert set(body) == {"model", "questions"}


def test_decide_rejects_empty_questions_and_too_many_images() -> None:
    client = _make_client({})
    with pytest.raises(ValueError):
        client.decide({"aliasId": "decider"}, {})
    with pytest.raises(ValueError):
        client.decide(
            {"aliasId": "decider"},
            {"q": {"type": "noul", "instructions": "x"}},
            images=[f"s3://b/tenant/t/{i}.jpg" for i in range(5)],
        )


def test_decide_surfaces_service_errors() -> None:
    client = _make_client(
        {},
        status=403,
        body={"error": {"code": "IMAGE_REFERENCE_NOT_ALLOWED", "message": "outside tenant"}},
    )
    with pytest.raises(ModelInvocationError):
        client.decide(
            {"aliasId": "decider"},
            {"q": {"type": "noul", "instructions": "x"}},
            images=["s3://derived/tenant/other/f.jpg"],
        )


class TestTheIdempotencyKeySeparatesNodeInstances:
    """Two instances of one node type in one execution must NOT present the same key.

    Found live, not by reading: a pipeline submits music detection and then music
    identification through two instances of ``audio-analysis-submit``. Both sent the same
    ``Idempotency-Key`` — ``node_id`` is the node TYPE — so the Models Service answered the
    identification request with the detection job. The identification wait registered on
    a job that had already finished, no completion event could ever arrive, and the
    execution sat in the wait until it was aborted. Nothing errored.

    The key now uses the node INSTANCE id. What must survive: a retry of the same instance
    still rejoins its job, and a caller with no instance id keeps the key it had.
    """

    def _keys(self, *, instance_id: str | None, calls: int = 1) -> list[str]:
        captured: list[dict] = []

        def request_fn(method, url, *, data, headers, timeout):
            captured.append(dict(headers or {}))
            return _FakeResponse(202, {"data": {"jobId": "j1", "status": "queued"}})

        context = {"execution_id": "exec-1", "node_id": "audio-analysis-submit"}
        if instance_id is not None:
            context["instance_id"] = instance_id
        client = ModelsClient(
            base_url="https://api.example.com",
            tenant_id="t-1",
            correlation_id="c-1",
            credentials_provider=lambda: None,
            request_fn=request_fn,
            caller_context=context,
        )
        for _ in range(calls):
            client.invoke("audioshake/music_detection", {"audioUri": "s3://b/k"}, async_=True)
        return [h["Idempotency-Key"] for h in captured]

    def test_two_instances_of_one_node_type_get_different_keys(self) -> None:
        detect = self._keys(instance_id="n_detect_submit")[0]
        identify = self._keys(instance_id="n_identify_submit")[0]
        assert detect != identify, (
            "two instances of one node presented the same idempotency key, so the Models "
            "Service will hand the second the first one's job"
        )

    def test_a_retried_instance_presents_the_same_key(self) -> None:
        """A Step Functions retry of the same node must still rejoin its in-flight job."""
        assert self._keys(instance_id="n_detect_submit") == self._keys(
            instance_id="n_detect_submit"
        )

    def test_calls_within_one_instance_still_differ(self) -> None:
        keys = self._keys(instance_id="n_detect_submit", calls=2)
        assert keys[0] != keys[1]

    def test_without_an_instance_id_the_node_type_still_keys_the_call(self) -> None:
        """An ad-hoc caller with no instance id keys on the type, as before the fix."""
        expected = hashlib.sha256(b"exec-1:audio-analysis-submit::0").hexdigest()
        assert self._keys(instance_id=None)[0] == expected
        assert self._keys(instance_id="")[0] == expected

    def test_the_instance_id_is_not_sent_as_attribution(self) -> None:
        """Only the declared callerContext fields cross the boundary; the service refuses others."""
        bodies: list[dict] = []

        def request_fn(method, url, *, data, headers, timeout):
            bodies.append(json.loads(data))
            return _FakeResponse(202, {"data": {"jobId": "j1"}})

        ModelsClient(
            base_url="https://api.example.com",
            tenant_id="t-1",
            correlation_id="c-1",
            credentials_provider=lambda: None,
            request_fn=request_fn,
            caller_context={
                "execution_id": "exec-1",
                "node_id": "audio-analysis-submit",
                "instance_id": "n_detect_submit",
            },
        ).invoke("audioshake/music_detection", {"audioUri": "s3://b/k"}, async_=True)
        assert bodies[0]["callerContext"] == {
            "nodeId": "audio-analysis-submit",
            "executionId": "exec-1",
        }
        assert bodies[0]["callerContext"] == {"nodeId": "audio-analysis-submit", "executionId": "exec-1"}


def test_segment_posts_the_image_and_prompt() -> None:
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "s1", "status": "queued"}})
    out = client.segment(
        {"providerId": "internal", "providerModelId": "huggingface/facebook/sam3#default"},
        {"kind": "url", "url": "https://example.com/f.jpg"},
        text="person",
        options={"maxInstances": 20},
    )
    assert out["jobId"] == "s1"
    assert captured["url"].endswith("/v1/models/segment")
    sent = json.loads(captured["data"])
    assert sent["input"] == {
        "image": {"kind": "url", "url": "https://example.com/f.jpg"},
        "text": "person",
        "options": {"maxInstances": 20},
    }


def test_segment_with_no_prompt_sends_only_the_image() -> None:
    """SAM 2 segments everything when no prompt is given."""
    captured: dict = {}
    client = _make_client(captured, body={"data": {"jobId": "s2", "status": "queued"}})
    client.segment("sam2", {"kind": "asset", "assetId": "a-1"})
    sent = json.loads(captured["data"])
    assert sent["input"] == {"image": {"kind": "asset", "assetId": "a-1"}}
