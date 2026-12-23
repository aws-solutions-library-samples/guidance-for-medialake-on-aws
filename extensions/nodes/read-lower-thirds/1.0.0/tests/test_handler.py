"""Unit tests for the read-lower-thirds node handler (1.0.0).

Verifies the node reads each extracted frame's on-screen card via the Models
Service (presigning s3:// frame URIs, passing https:// through), attaches the
parsed JSON reading to the frame as ``analysis`` while KEEPING the
``speaker_id`` join, degrades a single frame failure to an empty card by
default (and fails the node only under ``failOnError``), and never imports a
provider SDK.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput


def _manifest_support():
    """The shared manifest reader (``extensions/nodes/tests/_manifest_support.py``).

    Loaded by path: this suite runs in its own pytest process, where that directory is
    not importable. It reads ``parameters`` / derived ``config_schema`` / ``defaults`` /
    handles through the platform's own code, which is what these assertions need since
    R4 removed ``fields``/``config_schema``/``default_values`` from manifests and the
    handle contract replaced authored ``types`` with ``kinds``.
    """
    import importlib.util
    import sys as _sys
    from pathlib import Path as _Path

    name = "_manifest_support_for_node_tests"
    if name in _sys.modules:
        return _sys.modules[name]
    path = _Path(__file__).resolve().parents[3] / "tests" / "_manifest_support.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeModels:
    """Stub Models client: records invoke calls, replays responses in order."""

    def __init__(self, responses: list[dict[str, Any]] | dict[str, Any]) -> None:
        self._responses = responses if isinstance(responses, list) else [responses]
        self.invoke_calls: list[dict[str, Any]] = []

    def invoke(
        self,
        *,
        model: Any,
        input: dict[str, Any],
        mode: str,
        prompt: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.invoke_calls.append(
            {"model": model, "input": input, "mode": mode, "prompt": prompt, "metadata": metadata}
        )
        idx = min(len(self.invoke_calls) - 1, len(self._responses) - 1)
        resp = self._responses[idx]
        if isinstance(resp, Exception):
            raise resp
        return resp


class FakeS3Client:
    """Stub S3 client recording presign calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_presigned_url(
        self, *, ClientMethod: str, Params: dict[str, Any], ExpiresIn: int
    ) -> str:
        self.calls.append({"method": ClientMethod, "params": Params, "expires_in": ExpiresIn})
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Signature=test"


_DIRECT_REF = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
}


def _card(name=None, *, name_card=True, role=None, org=None) -> str:
    import json

    return json.dumps(
        {
            "nameCard": name_card,
            "name": name,
            "role": role,
            "organization": org,
            "branding": None,
            "headline": None,
            "verbatimText": [v for v in (name, role, org) if v],
            "unreadable": False,
        }
    )


def _resp(text: str) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": text}]},
        "provider": {"id": "bedrock"},
        "usage": {"inputTokens": 400, "outputTokens": 40},
    }


def _make_ctx(
    models: FakeModels,
    *,
    config_overrides: dict[str, Any] | None = None,
    s3: Any = None,
) -> NodeContext:
    config: dict[str, Any] = {
        "model": dict(_DIRECT_REF),
        "prompt": {"promptId": "lower-third-extraction", "range": "^1"},
    }
    if config_overrides:
        config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="read-lower-thirds",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        models=models,
        s3=s3,
        logger=logging.getLogger("test-read-lower-thirds"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _frames() -> list[dict[str, Any]]:
    return [
        {"time": 8.4, "speaker_id": "SPEAKER_00", "frameUri": "s3://frames/a.jpg"},
        {"time": 41.2, "speaker_id": "SPEAKER_01", "frameUri": "s3://frames/b.jpg"},
    ]


@pytest.fixture(autouse=True)
def _reset_s3_client():
    handler_module._s3_client = None
    yield
    handler_module._s3_client = None


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------


def test_reads_each_frame_and_keeps_the_speaker_join() -> None:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(
        [_resp(_card("Lizzy Burden", org="Example News")), _resp(_card(None, name_card=False))]
    )
    ctx = _make_ctx(models)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    frames = out.data["frames"]
    assert len(frames) == 2
    # Reading attached, speaker_id and frameUri preserved for the downstream join.
    assert frames[0]["speaker_id"] == "SPEAKER_00"
    assert frames[0]["frameUri"] == "s3://frames/a.jpg"
    assert frames[0]["analysis"]["name"] == "Lizzy Burden"
    assert frames[0]["analysis"]["nameCard"] is True
    assert frames[1]["analysis"]["nameCard"] is False
    assert out.data["named_count"] == 1
    assert out.data["frame_count"] == 2
    # One invoke per frame.
    assert len(models.invoke_calls) == 2


def test_s3_frames_are_presigned_and_fed_into_the_image_slot() -> None:
    fake_s3 = FakeS3Client()
    handler_module._s3_client = fake_s3
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models)

    handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://frames/a.jpg"}]})
    )

    slots = models.invoke_calls[0]["prompt"]["variables"]
    assert "X-Amz-Signature" in slots["image"]
    assert fake_s3.calls[0]["params"] == {"Bucket": "frames", "Key": "a.jpg"}


def test_https_frame_uri_is_passed_through_unsigned() -> None:
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models)
    url = "https://cdn.test/frames/a.jpg"

    handler.__wrapped__(ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": url}]}))

    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == url


def test_the_image_variable_and_max_tokens_are_forwarded() -> None:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models, config_overrides={"maxTokens": 256, "safetyChecker": False, "reasoningEffort": "none"})

    handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://f/a.jpg"}]})
    )

    # The frame goes as the ``image`` variable the node supplies; no slot name to configure.
    assert set(models.invoke_calls[0]["prompt"]["variables"]) == {"image"}
    assert models.invoke_calls[0]["prompt"]["promptRef"] == {
        "promptId": "lower-third-extraction",
        "range": "^1",
    }
    assert models.invoke_calls[0]["input"] == {"maxTokens": 256}
    assert models.invoke_calls[0]["metadata"] == {"safetyChecker": False}


def test_max_tokens_defaults_when_unset_and_zero_defers_to_provider() -> None:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels([_resp(_card("X")), _resp(_card("Y"))])
    ctx = _make_ctx(models, config_overrides={"reasoningEffort": "none"})
    handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://f/a.jpg"}]})
    )
    assert models.invoke_calls[0]["input"] == {"maxTokens": 1024}

    models2 = FakeModels(_resp(_card("Y")))
    ctx2 = _make_ctx(models2, config_overrides={"maxTokens": 0, "reasoningEffort": "none"})
    handler.__wrapped__(
        ctx2, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://f/a.jpg"}]})
    )
    assert models2.invoke_calls[0]["input"] == {}


def test_fenced_json_is_parsed() -> None:
    handler_module._s3_client = FakeS3Client()
    fenced = "```json\n" + _card("JD Vance", role="CANDIDATE") + "\n```"
    models = FakeModels(_resp(fenced))
    ctx = _make_ctx(models)

    out = handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://f/a.jpg"}]})
    )

    assert out.data["frames"][0]["analysis"]["name"] == "JD Vance"
    assert out.data["frames"][0]["analysis"]["role"] == "CANDIDATE"


# ---------------------------------------------------------------------------
# resilience
# ---------------------------------------------------------------------------


def test_one_frame_failure_degrades_by_default() -> None:
    """A single model error must not lose every other frame's reading."""
    handler_module._s3_client = FakeS3Client()
    models = FakeModels([_resp(_card("Lizzy Burden")), RuntimeError("model boom")])
    ctx = _make_ctx(models)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    frames = out.data["frames"]
    assert frames[0]["analysis"]["name"] == "Lizzy Burden"
    # The failed frame keeps its speaker join with an empty card + error string.
    assert frames[1]["speaker_id"] == "SPEAKER_01"
    assert frames[1]["analysis"]["nameCard"] is False
    assert frames[1]["read_error"] == "model boom"
    assert out.data["named_count"] == 1


def test_fail_on_error_raises() -> None:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels([RuntimeError("model boom")])
    ctx = _make_ctx(models, config_overrides={"failOnError": True})

    with pytest.raises(RuntimeError, match="model boom"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))


def test_frame_without_uri_is_kept_with_an_empty_card() -> None:
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": [{"speaker_id": "S0"}]}))

    assert models.invoke_calls == []
    assert out.data["frames"][0]["speaker_id"] == "S0"
    assert out.data["frames"][0]["analysis"]["nameCard"] is False
    assert out.data["frames"][0]["read_error"] == "missing frame uri"


def test_no_frames_is_a_clean_empty_output() -> None:
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": []}))

    assert out.data["frames"] == []
    assert out.data["frame_count"] == 0
    assert out.data["named_count"] == 0
    assert models.invoke_calls == []


def test_custom_frames_path_and_uri_field() -> None:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(
        models, config_overrides={"framesPath": "extract.frames", "frameUriField": "uri"}
    )

    out = handler.__wrapped__(
        ctx,
        NodeInput(data={"extract": {"frames": [{"speaker_id": "S0", "uri": "s3://f/a.jpg"}]}}),
    )

    assert out.data["frames"][0]["analysis"]["name"] == "X"


# ---------------------------------------------------------------------------
# config validation
# ---------------------------------------------------------------------------


def test_missing_model_or_prompt_raises() -> None:
    ctx = _make_ctx(FakeModels(_resp(_card("X"))), config_overrides={"model": None})
    with pytest.raises(ValueError, match="'model' config field is required"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    ctx = _make_ctx(FakeModels(_resp(_card("X"))), config_overrides={"prompt": {}})
    with pytest.raises(ValueError, match="must reference a prompt by promptId"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))


@pytest.mark.parametrize(
    "bad_uri", ["s3://bucket-only-no-key", "frames/a.jpg", "http://x.test/a.jpg"]
)
def test_unusable_frame_uri_degrades_not_crashes(bad_uri: str) -> None:
    """A malformed URI is a per-frame read error under the default policy."""
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models)

    out = handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": bad_uri}]})
    )

    assert out.data["frames"][0]["analysis"]["nameCard"] is False
    assert "read_error" in out.data["frames"][0]
    assert models.invoke_calls == []


# ---------------------------------------------------------------------------
# manifest facts
# ---------------------------------------------------------------------------


def test_manifest_is_read_only_and_not_map_compatible() -> None:
    import json

    version_root = Path(handler_module.__file__).resolve().parents[1]
    manifest = json.loads((version_root / "node-manifest.json").read_text())
    assert manifest["version"] == "1.0.0"
    assert manifest["write_scope"] == "read_only"
    assert manifest["map_compatible"] is False


def test_handler_source_has_no_provider_sdk_imports() -> None:
    source = Path(handler_module.__file__).read_text()
    for forbidden in ("bedrock", "anthropic", "openai.", "fireworks"):
        assert forbidden not in source.lower(), forbidden


# ---------------------------------------------------------------------------
# aggregating mode (1.1.0): readings come from a map-items fan-out
# ---------------------------------------------------------------------------


class FakeS3Helpers:
    """Stub S3Helpers serving get_json from a dict; records reads."""

    def __init__(self, objects: dict[str, Any]) -> None:
        self._objects = objects
        self.reads: list[str] = []

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if uri not in self._objects:
            raise KeyError(f"no such object: {uri}")
        value = self._objects[uri]
        if isinstance(value, Exception):
            raise value
        return value


_MANIFEST_URI = "s3://bucket-1/executions/t-1/pipe-1/exec-1/nodes/n_map/manifest.json"


def _chunk(index: int, *, item_count: int = 1) -> dict[str, Any]:
    return {
        "index": index,
        "chunk_id": f"chunk-{index}",
        "item_count": item_count,
        "output_uri": f"s3://bucket-1/chunks/{index}/output.json",
        "failure_uri": f"s3://bucket-1/chunks/{index}/failure.json",
    }


def _chunk_output(image_uri: str, *, name: str | None, name_card: bool = True) -> dict[str, Any]:
    """A node output envelope as analyze-image writes it into a chunk."""
    return {
        "source_instance_id": "n_analyze_image",
        "data": {
            "analysis": {
                "nameCard": name_card,
                "name": name,
                "role": None,
                "organization": None,
                "branding": None,
                "headline": None,
                "verbatimText": [],
                "unreadable": False,
            },
            "image_uri": image_uri,
        },
    }


def _map_s3(readings: dict[str, str | None], *, item_count: int = 1) -> FakeS3Helpers:
    chunks = [_chunk(i, item_count=item_count) for i in range(len(readings))]
    objects: dict[str, Any] = {_MANIFEST_URI: {"chunks": chunks, "item_count": len(chunks)}}
    for i, (uri, name) in enumerate(readings.items()):
        objects[f"s3://bucket-1/chunks/{i}/output.json"] = _chunk_output(
            uri, name=name, name_card=name is not None
        )
    return FakeS3Helpers(objects)


def test_map_mode_attaches_readings_by_frame_uri_and_makes_no_model_calls() -> None:
    """The whole point: the Map read the frames, the join is restored here."""
    s3 = _map_s3({"s3://frames/a.jpg": "Kristen Hawn", "s3://frames/b.jpg": None})
    models = FakeModels([])
    ctx = _make_ctx(models, config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    frames = out.data["frames"]
    assert len(frames) == 2
    # speaker_id survives — it came from this node's own input, not from the Map.
    assert frames[0]["speaker_id"] == "SPEAKER_00"
    assert frames[0]["analysis"]["name"] == "Kristen Hawn"
    assert frames[0]["analysis"]["nameCard"] is True
    assert frames[1]["speaker_id"] == "SPEAKER_01"
    assert frames[1]["analysis"]["nameCard"] is False
    assert out.data["named_count"] == 1
    assert out.data["frame_count"] == 2
    # No inline vision calls at all: that work already happened in the Map.
    assert models.invoke_calls == []


def test_map_mode_reads_the_manifest_once_then_each_chunk_output() -> None:
    s3 = _map_s3({"s3://frames/a.jpg": "A", "s3://frames/b.jpg": "B"})
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    assert s3.reads[0] == _MANIFEST_URI
    assert s3.reads.count(_MANIFEST_URI) == 1
    assert "s3://bucket-1/chunks/0/output.json" in s3.reads
    assert "s3://bucket-1/chunks/1/output.json" in s3.reads


def test_frame_with_no_reading_in_the_map_degrades_to_an_empty_card() -> None:
    """A failed chunk loses one frame's name, never the other frames'."""
    s3 = _map_s3({"s3://frames/a.jpg": "Only A"})  # nothing for b.jpg
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    frames = out.data["frames"]
    assert frames[0]["analysis"]["name"] == "Only A"
    assert frames[1]["analysis"]["nameCard"] is False
    assert frames[1]["read_error"] == "no reading in map output"
    assert frames[1]["speaker_id"] == "SPEAKER_01"
    assert out.data["named_count"] == 1


def test_fail_on_error_raises_when_the_map_produced_no_reading() -> None:
    s3 = _map_s3({"s3://frames/a.jpg": "Only A"})
    ctx = _make_ctx(
        FakeModels([]),
        config_overrides={"mapManifestUri": _MANIFEST_URI, "failOnError": True},
        s3=s3,
    )

    with pytest.raises(ValueError, match="no reading in the map output"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))


def test_a_chunk_holding_more_than_one_frame_is_refused() -> None:
    """analyze-image reads ONE imageUri, so a bigger chunk drops frames silently."""
    s3 = _map_s3({"s3://frames/a.jpg": "A", "s3://frames/b.jpg": "B"}, item_count=2)
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    with pytest.raises(ValueError, match="exactly one frame each"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))


def test_manifest_without_a_chunks_list_raises() -> None:
    s3 = FakeS3Helpers({_MANIFEST_URI: {"item_count": 0}})
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    with pytest.raises(ValueError, match="no 'chunks' list"):
        handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))


def test_an_unreadable_chunk_output_is_skipped_not_fatal() -> None:
    s3 = _map_s3({"s3://frames/a.jpg": "A", "s3://frames/b.jpg": "B"})
    s3._objects["s3://bucket-1/chunks/1/output.json"] = RuntimeError("gone")
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    frames = out.data["frames"]
    assert frames[0]["analysis"]["name"] == "A"
    assert frames[1]["read_error"] == "no reading in map output"


def test_a_chunk_output_without_a_data_envelope_is_skipped() -> None:
    s3 = _map_s3({"s3://frames/a.jpg": "A"})
    s3._objects["s3://bucket-1/chunks/0/output.json"] = {"results": [{"analysis": {}}]}
    ctx = _make_ctx(FakeModels([]), config_overrides={"mapManifestUri": _MANIFEST_URI}, s3=s3)

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    assert out.data["frames"][0]["read_error"] == "no reading in map output"
    assert out.data["named_count"] == 0


def test_blank_map_manifest_uri_still_reads_inline() -> None:
    """An empty string must not be mistaken for 'aggregate'."""
    handler_module._s3_client = FakeS3Client()
    models = FakeModels([_resp(_card("Inline Read")), _resp(_card(None, name_card=False))])
    ctx = _make_ctx(models, config_overrides={"mapManifestUri": "   "})

    out = handler.__wrapped__(ctx, NodeInput(data={"frames": _frames()}))

    assert out.data["frames"][0]["analysis"]["name"] == "Inline Read"
    assert len(models.invoke_calls) == 2


def test_map_mode_declares_the_field_it_reads() -> None:
    import json

    version_root = Path(handler_module.__file__).resolve().parents[1]
    manifest = json.loads((version_root / "node-manifest.json").read_text())
    ms = _manifest_support()
    assert "mapManifestUri" in ms.parameter_names(manifest)
    assert "mapManifestUri" in ms.config_schema(manifest)["properties"]
    assert ms.parameter(manifest, "mapManifestUri").get("default") == ""
    # Still the aggregator, never a Map processor itself.
    assert manifest["map_compatible"] is False


# ---------------------------------------------------------------------------
# 1.2.0 — reasoningEffort on the inline path
# ---------------------------------------------------------------------------


def _inline_input(config_overrides: dict[str, Any]) -> dict[str, Any]:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_resp(_card("X")))
    ctx = _make_ctx(models, config_overrides=config_overrides)
    handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "S0", "frameUri": "s3://f/a.jpg"}]})
    )
    return models.invoke_calls[0]["input"]


@pytest.mark.parametrize("config", [{}, {"reasoningEffort": None}, {"reasoningEffort": "low"}])
def test_reasoning_effort_defaults_to_low(config: dict[str, Any]) -> None:
    assert _inline_input(config) == {"maxTokens": 1024, "reasoning": {"effort": "low"}}


@pytest.mark.parametrize("value", ["", "none"])
def test_no_reasoning_effort_sends_the_1_1_0_request(value: str) -> None:
    assert _inline_input({"reasoningEffort": value}) == {"maxTokens": 1024}


def test_an_unknown_reasoning_effort_is_refused_naming_the_node() -> None:
    with pytest.raises(ValueError, match="read-lower-thirds: reasoningEffort"):
        _inline_input({"reasoningEffort": "max"})


def test_the_manifest_declares_reasoning_effort_default_low() -> None:
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    effort = next(p for p in manifest["parameters"] if p["name"] == "reasoningEffort")
    assert effort["default"] == "low"
    assert [o["value"] for o in effort["options"]] == ["none", "low", "medium", "high"]
