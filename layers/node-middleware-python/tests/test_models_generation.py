"""Tests for the phase 3 Models client verbs: ``vision``, ``generate_audio``, ``generate_video``.

All HTTP is mocked: no model is called. The run cap error names (429
``RUN_GENERATION_LIMIT``, 400 ``RUN_ID_REQUIRED``) are the ones the Models Service
answers with (plan section 4.4).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from medialake_node_core.models import (
    IDEMPOTENCY_HEADER,
    GenerationLimitReached,
    ModelInvocationError,
    ModelsClient,
)

_MODEL = {"kind": "alias", "aliasId": "a-1"}
_IMAGE = "s3://derived/tenant/t-1/assets/a/proxy.jpg"


class _Response:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self._body


def _client(
    status: int = 200, body: dict[str, Any] | None = None
) -> tuple[ModelsClient, list[dict[str, Any]]]:
    captured: list[dict[str, Any]] = []
    answer = body if body is not None else {"data": {"jobId": "j-1", "status": "queued"}}

    def request_fn(method: str, url: str, **kwargs: Any) -> Any:
        captured.append({"method": method, "url": url, **kwargs})
        return _Response(status, answer)

    client = ModelsClient(
        base_url="https://api.example.com",
        tenant_id="t-1",
        correlation_id="c-1",
        request_fn=request_fn,
        caller_context={"pipeline_id": "p-1", "node_id": "n-1", "execution_id": "e-1"},
    )
    return client, captured


def _body(call: dict[str, Any]) -> dict[str, Any]:
    return json.loads(call["data"])


# --- vision -----------------------------------------------------------------


def test_vision_posts_images_and_options() -> None:
    client, captured = _client(body={"data": {"results": []}})

    out = client.vision(_MODEL, [_IMAGE], top_k=5, threshold=0.4)

    assert out == {"results": []}
    assert captured[0]["method"] == "POST"
    assert captured[0]["url"] == "https://api.example.com/v1/models/vision"
    body = _body(captured[0])
    assert body["model"] == {"aliasId": "a-1"}
    assert body["input"] == {"images": [_IMAGE]}
    assert body["options"] == {"topK": 5, "threshold": 0.4}


def test_vision_sends_no_options_when_none_are_given() -> None:
    client, captured = _client(body={"data": {}})

    client.vision(_MODEL, [_IMAGE])

    assert "options" not in _body(captured[0])


@pytest.mark.parametrize(
    "images",
    [[], [_IMAGE] * 9, ["https://example.com/a.jpg"]],
    ids=["none", "nine", "not-s3"],
)
def test_vision_refuses_images_the_route_cannot_take(images: list[str]) -> None:
    client, captured = _client()

    with pytest.raises(ValueError):
        client.vision(_MODEL, images)
    assert captured == []


@pytest.mark.parametrize(
    ("kwargs"),
    [{"top_k": 0}, {"top_k": 21}, {"threshold": -0.1}, {"threshold": 1.5}],
)
def test_vision_refuses_out_of_range_options(kwargs: dict[str, Any]) -> None:
    client, captured = _client()

    with pytest.raises(ValueError):
        client.vision(_MODEL, [_IMAGE], **kwargs)
    assert captured == []


# --- generate_audio / generate_video -----------------------------------------


def test_generate_audio_posts_the_input() -> None:
    client, captured = _client()

    out = client.generate_audio(
        _MODEL, "a bell", duration_seconds=3, voice_id="v_1", wait_seconds=0
    )

    assert out == {"jobId": "j-1", "status": "queued"}
    assert captured[0]["url"] == "https://api.example.com/v1/models/generate/audio"
    body = _body(captured[0])
    assert body["model"] == {"aliasId": "a-1"}
    assert body["input"] == {"prompt": "a bell", "durationSeconds": 3, "voiceId": "v_1"}
    assert body["waitSeconds"] == 0
    assert body["callerContext"]["executionId"] == "e-1"


def test_the_root_run_id_goes_out_as_root_execution_id() -> None:
    from medialake_node_core.models import _camel_caller_context

    assert _camel_caller_context({"execution_id": "e-1", "root_execution_id": "e-0"}) == {
        "executionId": "e-1",
        "rootExecutionId": "e-0",
    }
    assert "rootExecutionId" not in _camel_caller_context({"execution_id": "e-1"})


def test_generate_video_posts_the_input() -> None:
    client, captured = _client()

    client.generate_video(
        _MODEL,
        "a wave",
        image={"kind": "asset", "assetId": "as-1"},
        duration_seconds=2,
        source_asset_ids=["as-1"],
    )

    assert captured[0]["url"] == "https://api.example.com/v1/models/generate/video"
    body = _body(captured[0])
    assert body["input"] == {
        "prompt": "a wave",
        "image": {"kind": "asset", "assetId": "as-1"},
        "durationSeconds": 2,
        "sourceAssetIds": ["as-1"],
    }
    assert "waitSeconds" not in body


def test_generate_video_refuses_both_image_forms() -> None:
    client, captured = _client()

    with pytest.raises(ValueError):
        client.generate_video(
            _MODEL, "x", image_url="https://e.com/a.jpg", image={"kind": "asset", "assetId": "a"}
        )
    with pytest.raises(ValueError):
        client.generate_video(_MODEL)
    assert captured == []


@pytest.mark.parametrize("seconds", [0, 61])
def test_generation_refuses_a_duration_the_route_refuses(seconds: int) -> None:
    client, captured = _client()

    with pytest.raises(ValueError):
        client.generate_audio(_MODEL, "x", duration_seconds=seconds)
    with pytest.raises(ValueError):
        client.generate_video(_MODEL, "x", duration_seconds=seconds)
    assert captured == []


# --- shared Idempotency-Key path ---------------------------------------------


def test_the_three_verbs_share_the_idempotency_key_sequence() -> None:
    """Same per-call key formula as ``generate_image``: a retry of the node replays keys."""
    first, first_calls = _client(body={"data": {}})
    first.vision(_MODEL, [_IMAGE])
    first.generate_audio(_MODEL, "a")
    first.generate_video(_MODEL, "b")

    reference, reference_calls = _client(body={"data": {}})
    for _ in range(3):
        reference.generate_image(_MODEL, "c")

    keys = [c["headers"][IDEMPOTENCY_HEADER] for c in first_calls]
    assert all(keys)
    assert len(set(keys)) == 3
    assert keys == [c["headers"][IDEMPOTENCY_HEADER] for c in reference_calls]

    retry, retry_calls = _client(body={"data": {}})
    retry.vision(_MODEL, [_IMAGE])
    retry.generate_audio(_MODEL, "a")
    retry.generate_video(_MODEL, "b")
    assert keys == [c["headers"][IDEMPOTENCY_HEADER] for c in retry_calls]


# --- run cap errors -------------------------------------------------------------


@pytest.mark.parametrize("verb", ["generate_audio", "generate_video"])
def test_run_generation_limit_is_typed(verb: str) -> None:
    client, _ = _client(
        status=429,
        body={"error": {"code": "RUN_GENERATION_LIMIT", "message": "run used 5 of 5"}},
    )

    with pytest.raises(GenerationLimitReached) as caught:
        getattr(client, verb)(_MODEL, "x")

    assert caught.value.code == "RUN_GENERATION_LIMIT"
    assert caught.value.status_code == 429
    assert str(caught.value) == "run used 5 of 5"
    assert caught.value.limit is None
    assert caught.value.used is None
    # Still a ModelInvocationError, so a node's generic handler sees it too.
    assert isinstance(caught.value, ModelInvocationError)


@pytest.mark.parametrize("verb", ["generate_audio", "generate_video"])
def test_run_generation_limit_carries_limit_and_used(verb: str) -> None:
    client, _ = _client(
        status=429,
        body={
            "error": {
                "code": "RUN_GENERATION_LIMIT",
                "message": "run used 2 of 2",
                "details": {"limit": 2, "used": 2},
            }
        },
    )

    with pytest.raises(GenerationLimitReached) as caught:
        getattr(client, verb)(_MODEL, "x")

    assert (caught.value.limit, caught.value.used) == (2, 2)


def test_other_429_is_not_the_generation_limit() -> None:
    client, _ = _client(status=429, body={"error": {"code": "THROTTLED", "message": "slow"}})

    with pytest.raises(ModelInvocationError) as caught:
        client.generate_audio(_MODEL, "x")

    assert not isinstance(caught.value, GenerationLimitReached)


def test_run_id_required_raises_as_a_plain_error() -> None:
    """The layer always sends the run id; a 400 for it is a bug, never a limit."""
    client, _ = _client(
        status=400, body={"error": {"code": "RUN_ID_REQUIRED", "message": "no executionId"}}
    )

    with pytest.raises(ModelInvocationError) as caught:
        client.generate_video(_MODEL, "x")

    assert caught.value.code == "RUN_ID_REQUIRED"
    assert caught.value.status_code == 400
    assert not isinstance(caught.value, GenerationLimitReached)


def test_the_node_context_sends_the_root_run_to_the_models_client() -> None:
    from node_middleware.decorator import _build_node_context

    ctx_dict = {
        "tenant_id": "t-1",
        "pipeline_id": "p-1",
        "execution_id": "e-child",
        "root_execution_id": "e-root",
        "node_id": "generate-audio",
        "instance_id": "n_1",
        "version": "1.0.0",
        "config": {},
    }
    ctx = _build_node_context(
        ctx_dict, correlation_id="c-1", node_run_id="nr-1", content_bucket=None, event_bus_name="bus"
    )
    assert ctx.root_execution_id == "e-root"
    assert ctx.models.caller_context["root_execution_id"] == "e-root"
