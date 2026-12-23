"""content-routing-classify: variables filled for the v3 Prompt Service prompt; answer read from the contract."""

from __future__ import annotations

import io
import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput
from PIL import Image

BUCKET = "derived"
STEM = "tenant/t-1/assets/a1/representations/rep-f/v1/showframe_."
PROMPT = {"promptId": "prm-first", "range": "^1"}


def _jpeg(seed: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), (seed % 255, 80, 160)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeS3Client:
    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        return {"Body": io.BytesIO(_jpeg(len(Key)))}


class Signer:
    def generate_presigned_url(self, op: str, Params: dict[str, str], ExpiresIn: int) -> str:
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?sig=1"


class FakeModels:
    def __init__(self, obj: dict[str, Any] | None, violations: list | None = None) -> None:
        self.obj, self.violations, self.calls = obj, violations, []

    def invoke(
        self,
        *,
        model: Any,
        input: dict[str, Any],
        mode: str,
        prompt: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"model": model, "input": input, "mode": mode, "prompt": prompt})
        out: dict[str, Any] = {
            "output": {"messages": [], "toolCalls": []},
            "usage": {"inputTokens": 5000, "outputTokens": 100},
            "generation": {
                "prompt": {
                    "promptId": "prm-first",
                    "slug": "content-routing-first-pass-prompt",
                    "version": 3,
                }
            },
        }
        if self.obj is not None:
            out["output"]["object"] = self.obj
        if self.violations:
            out["diagnostics"] = {"schemaViolations": self.violations}
        return out


def _answer(dc: float, fc: float, domain: str = "news", form: str = "news_form") -> dict[str, Any]:
    return {
        "editorial_domain": domain,
        "editorial_domain_confidence": dc,
        "program_form": form,
        "program_form_confidence": fc,
        "production_stage": "finished_program",
        "production_stage_confidence": 0.9,
    }


EVIDENCE = {
    "asset_id": "a1",
    "frames": [
        {
            "uri": f"s3://{BUCKET}/{STEM}{i:07d}.jpg",
            "timestampSeconds": i,
            "target": i / 600,
            "batch": "A",
        }
        for i in range(10, 600, 37)
    ][:16],
    "sheet_frames": [
        {"uri": f"s3://{BUCKET}/{STEM}{i:07d}.jpg", "timestampSeconds": i, "target": i / 600}
        for i in range(10, 600, 18)
    ][:32],
    "technical_facts": "duration 10m00s; 1920x1080; 25 fps; 1 audio track(s), 2 channel(s); text tracks 0",
    "duration_seconds": 600.0,
    "has_audio": True,
    "audio_regions": [
        {"start": 75.0, "end": 105.0},
        {"start": 285.0, "end": 315.0},
        {"start": 495.0, "end": 525.0},
    ],
    "evidence_uri": "s3://pipe/evidence.json",
}


@pytest.fixture(autouse=True)
def _signer(monkeypatch):
    monkeypatch.setattr(h, "_s3v4", lambda: Signer())


def _ctx(models: FakeModels, **cfg: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p",
        execution_id="e",
        correlation_id="c",
        tenant_id="t-1",
        node_id="content-routing-classify",
        instance_id="n_first",
        version="2.0.0",
        config={"prompt": PROMPT, **cfg},
        models=models,
        logger=logging.getLogger("t"),
        data_bucket="pipe",
        execution_prefix="executions/t-1/p/e/",
    )
    ctx.s3 = type("S3", (), {"client": FakeS3Client()})()
    saved: dict[str, bytes] = {}
    ctx.save_artifact = lambda name, data, ct="": (
        saved.setdefault(name, data) and f"s3://pipe/executions/{name}"
    )
    ctx._saved = saved
    ctx.node_output = lambda ref: dict(EVIDENCE)
    ctx.record_model_invocation_from_result = lambda result, **kw: None
    return ctx


def _run(models: FakeModels, data: dict[str, Any] | None = None, **cfg: Any):
    ctx = _ctx(models, **cfg)
    return ctx, h.handler.__wrapped__(ctx, NodeInput(data=dict(EVIDENCE) if data is None else data))


def test_first_pass_fills_the_prompt_variables_and_accepts() -> None:
    models = FakeModels(_answer(0.97, 0.96))
    _, out = _run(models, tier="first_pass")
    call = models.calls[0]
    assert call["mode"] == "chat" and call["model"] == h.DEFAULT_MODEL
    assert call["prompt"]["type"] == "prompt_service" and call["prompt"]["promptRef"] == PROMPT
    assert "messages" not in call["input"] and "tools" not in call["input"]
    assert (
        call["input"]["reasoning"] == {"effort": "low"}
        and call["input"]["maxTokens"] == h.REASONING_TOKENS
    )
    variables = call["prompt"]["variables"]
    assert call["prompt"]["promptRef"] == {"promptId": "prm-first", "range": "^1"}
    assert variables["technical_facts"].startswith("duration 10m00s")
    frames = variables["frames"]
    assert (
        frames[0]["image"].startswith("https://derived.s3.amazonaws.com/")
        and frames[0]["seconds"] == 10
    )
    assert frames[0]["position"] == "2%" and len(frames) == 16
    assert out.data["routed_to"] == "accept" and out.data["frames_used"] == 16
    r = out.data["routing"]
    assert r["routingStatus"] == "routed" and r["routingTier"] == "first_pass"
    assert r["editorialDomain"] == "news" and r["programForm"] == "news_form"
    assert r["routingQuestionSet"] == "content-routing-first-pass-prompt@3"
    assert r["routingEvidence"] == "s3://pipe/evidence.json"


def test_first_pass_escalates_below_threshold_or_on_contract_violation() -> None:
    _, out = _run(FakeModels(_answer(0.97, 0.90)), tier="first_pass")
    assert (
        out.data["routed_to"] == "escalate" and out.data["routing"]["routingStatus"] == "uncertain"
    )
    _, out = _run(FakeModels(_answer(0.97, 0.90)), tier="first_pass", escalationThreshold=0.9)
    assert out.data["routed_to"] == "accept"
    _, out = _run(
        FakeModels(
            _answer(0.99, 0.99, domain="cooking"),
            violations=[{"path": "editorial_domain", "message": "enum"}],
        ),
        tier="first_pass",
    )
    assert out.data["routed_to"] == "escalate" and out.data["schema_violations"]


def test_no_answer_object_is_an_error() -> None:
    with pytest.raises(h.ClassifyError, match="no answer object.*maxTokens=8000"):
        _run(FakeModels(None), tier="first_pass")


def test_reasoning_none_uses_the_answer_budget() -> None:
    models = FakeModels(_answer(0.97, 0.96))
    _run(models, tier="first_pass", reasoningEffort="none")
    assert (
        models.calls[0]["input"]["maxTokens"] == h.ANSWER_TOKENS
        and "reasoning" not in models.calls[0]["input"]
    )


def test_prompt_reference_is_required() -> None:
    ctx = _ctx(FakeModels(_answer(0.9, 0.9)), tier="first_pass")
    ctx.config.pop("prompt")
    with pytest.raises(h.ClassifyError, match="'prompt'"):
        h.handler.__wrapped__(ctx, NodeInput(data=dict(EVIDENCE)))


SHEETS = {
    "sheet_uris": [
        "s3://pipe/executions/t-1/p/e/nodes/n_cs/artifacts/contact-sheet-1.jpg",
        "s3://pipe/executions/t-1/p/e/nodes/n_cs/artifacts/contact-sheet-2.jpg",
    ]
}


def test_second_tier_reads_sheet_uris_and_transcript_variables() -> None:
    models = FakeModels(_answer(0.9, 0.85, domain="music", form="music_form"))
    transcript = {
        "language": "en",
        "segments": [
            {"timeRange": {"start_time": {"value": 80.0}}, "text": "Make some noise!"},
            {"timeRange": {"start_time": {"value": 300.0}}, "text": "This next song"},
        ],
    }
    ctx = _ctx(models, tier="second_tier", reasoningEffort="medium")
    ctx.node_output = lambda ref: {
        "routing_contact_sheets": SHEETS,
        "routing_transcript": transcript,
    }.get(ref, dict(EVIDENCE))
    out = h.handler.__wrapped__(ctx, NodeInput(data=dict(SHEETS)))
    slots = models.calls[0]["prompt"]["variables"]
    assert ctx._saved == {}  # the node no longer composes images
    assert (
        slots["sheet_1"].startswith("https://pipe.s3.amazonaws.com/")
        and "contact-sheet-1.jpg" in slots["sheet_1"]
    )
    assert "sheet_2" in slots
    assert slots["has_audio"] is True and slots["audio_language"] == "en"
    assert slots["transcript_excerpts"].splitlines() == [
        "- at 1:15: Make some noise!",
        "- at 4:45: This next song",
        "- at 8:15: (no speech)",
    ]
    assert models.calls[0]["input"]["reasoning"] == {"effort": "medium"}
    r = out.data["routing"]
    assert out.data["routed_to"] == "final" and r["routingTier"] == "second_tier"
    assert r["routingStatus"] == "routed_escalated" and r["routingAudioLanguage"] == "en"
    assert out.data["frames_used"] == 2  # sheets, not frames


def test_second_tier_without_audio_and_violations() -> None:
    models = FakeModels(_answer(0.9, 0.9))
    ev = dict(EVIDENCE, has_audio=False, audio_regions=[])
    ctx = _ctx(models, tier="second_tier")
    ctx.node_output = lambda ref: {"routing_contact_sheets": SHEETS, "routing_transcript": {}}.get(
        ref, ev
    )
    h.handler.__wrapped__(ctx, NodeInput(data=dict(SHEETS)))
    slots = models.calls[0]["prompt"]["variables"]
    assert slots["has_audio"] is False and "transcript_excerpts" not in slots
    bad = _ctx(
        FakeModels(_answer(0.9, 0.9), violations=[{"path": "program_form", "message": "enum"}]),
        tier="second_tier",
    )
    bad.node_output = lambda ref: {
        "routing_contact_sheets": SHEETS,
        "routing_transcript": {"segments": []},
    }.get(ref, dict(EVIDENCE))
    with pytest.raises(h.ClassifyError, match="output contract"):
        h.handler.__wrapped__(bad, NodeInput(data=dict(SHEETS)))


def test_second_tier_requires_contact_sheets() -> None:
    ctx = _ctx(FakeModels(_answer(0.9, 0.9)), tier="second_tier")
    ctx.node_output = lambda ref: dict(EVIDENCE) if ref == "routing_evidence" else {}
    with pytest.raises(h.ClassifyError, match="contact sheets"):
        h.handler.__wrapped__(ctx, NodeInput(data={}))


def test_output_matches_the_declared_schema() -> None:
    """Every declared output path is emitted and nothing undeclared is (gate G15's source)."""
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    _, out = _run(FakeModels(_answer(0.97, 0.96)), tier="first_pass")
    assert_output_matches_manifest(out.data, manifest)
