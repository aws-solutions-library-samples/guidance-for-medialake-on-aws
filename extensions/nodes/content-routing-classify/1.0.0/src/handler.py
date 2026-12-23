"""``content-routing-classify`` — route a video by content type, programme form and production stage.

Two tiers of the same node (the evaluated configuration). The wording — rubric,
decision rules, frame and sheet layout, and the answer's shape — is a Prompt Service prompt
referenced by ``prompt`` (``content-routing-first-pass-prompt`` /
``content-routing-second-tier-prompt``). This node only fills the prompt's variables and reads the
contracted answer:

* ``first_pass`` — up to 16 evidence frames (a ``frames`` list of ``{seconds, position, image}``) and
  the technical facts; reasoning ``low``. Confident when BOTH the content-type and programme-form
  confidence reach ``escalationThreshold`` (default 0.95) and the answer conforms to the
  contract; otherwise ``routed_to = "escalate"``.
* ``second_tier`` — the two contact sheets a ``contact-sheet`` node composed from the evidence
  node's 32 ``sheet_frames`` (read from ``sheetNode``'s ``sheet_uris``), technical facts and three
  audio-transcript excerpts from the upstream transcription; reasoning ``medium``. Always final.

The model is called through the Models Service (``ctx.models.invoke``, chat mode, prompt
reference + variables); frames and sheets travel as presigned URLs in media variables. Output ``routing`` is the
``analysis.content-routing`` namespace value that ``update-asset-metadata`` writes
(``sourcePath: routing``); ``routed_to`` drives the ``conditional-branch`` after the first pass.
"""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

DEFAULT_MODEL: dict[str, Any] = {"kind": "providerModel", "providerId": "bedrock",
                                 "providerModelId": "amazon.nova-2-lite-v1:0"}
POLICY_VERSION = "routing-policy/1.1.0"
URL_TTL_SECONDS = 1800
FACETS = ("editorial_domain", "program_form", "production_stage")
MAX_FRAMES = 16
MAX_SHEETS = 2
#: Output budget without reasoning: one six-field answer fits easily.
ANSWER_TOKENS = 2000
#: With reasoning on, thinking shares the budget; the evaluation ran at 8000 (at 2000, medium
#: effort could think through the whole budget and never answer).
REASONING_TOKENS = 8000


class ClassifyError(RuntimeError):
    """The node cannot build a request or got no usable answer."""


def _s3v4():
    import boto3  # noqa: PLC0415
    from botocore.config import Config  # noqa: PLC0415

    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _presign(client: Any, uri: str) -> str:
    bucket, _, key = uri[len("s3://"):].partition("/")
    return client.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key},
                                         ExpiresIn=URL_TTL_SECONDS)


#: The default binding: every version of the prompt's current major.
DEFAULT_RANGE = "^1"


def _prompt_ref(cfg: dict[str, Any]) -> dict[str, str]:
    """``promptRef``: the id plus ONE of version, label, range (default the current major)."""
    p = cfg.get("prompt")
    if not isinstance(p, dict) or not p.get("promptId"):
        raise ClassifyError("content-routing-classify: 'prompt' must reference a prompt by promptId")
    ref = {"promptId": str(p["promptId"])}
    for key in ("version", "label", "range"):
        value = p.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            return ref
    ref["range"] = DEFAULT_RANGE
    return ref


def _binding(ref: dict[str, str]) -> str:
    return ref.get("version") or ref.get("label") or ref.get("range") or ""


def _evidence(ctx: NodeContext, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("frames"):
        return data
    alias = (ctx.config or {}).get("evidenceNode") or "routing_evidence"
    out = ctx.node_output(alias) or {}
    if not out.get("frames"):
        raise ClassifyError(f"no evidence frames: neither the upstream payload nor node '{alias}' carries them")
    return out


def _segment_start(segment: dict[str, Any]) -> float | None:
    """Start time in seconds from any segment shape the transcription nodes emit:
    ``start`` (s), ``startMs``, ``startTime.value`` or OTIO ``timeRange.start_time.value``."""
    candidates: list[Any] = [segment.get("start")]
    if segment.get("startMs") is not None:
        try:
            return float(segment["startMs"]) / 1000.0
        except (TypeError, ValueError):
            pass
    candidates.append((segment.get("startTime") or {}).get("value"))
    tr = segment.get("timeRange") or segment.get("time_range") or {}
    candidates.append((tr.get("start_time") or tr.get("startTime") or {}).get("value"))
    for c in candidates:
        try:
            if c is not None:
                return float(c)
        except (TypeError, ValueError):
            continue
    return None


def _transcript_excerpts(data: dict[str, Any], regions: list[dict[str, float]]) -> tuple[str, str]:
    """``- at m:ss: text`` per region from the transcription's segments, and the language."""
    segments = data.get("segments") or []
    lines = []
    for r in regions:
        lo, hi = float(r["start"]), float(r["end"])
        texts = [(s.get("text") or "").strip() for s in segments
                 if (st := _segment_start(s)) is not None and lo - 1.0 <= st < hi + 0.5]
        text = " ".join(t for t in texts if t)
        at = int(lo)
        lines.append((at, text))
    if not any(t for _, t in lines) and data.get("text"):
        lines = [(int(regions[0]["start"]) if regions else 0, str(data["text"])[:1800])]
    rendered = "\n".join(f"- at {at // 60}:{at % 60:02d}: {(t or '(no speech)')[:600]}" for at, t in lines)
    return rendered, str(data.get("language") or "")


def _first_pass_variables(evidence: dict[str, Any], sign) -> dict[str, Any]:
    """The v3 prompt's variables: a ``frames`` list of ``{seconds, position, image}``."""
    frames = [
        {
            "seconds": int(f.get("timestampSeconds") or 0),
            "position": f"{float(f.get('target') or 0):.0%}",
            "image": sign(f["uri"]),
        }
        for f in (evidence.get("frames") or [])[:MAX_FRAMES]
    ]
    return {"technical_facts": evidence.get("technical_facts") or "unknown", "frames": frames}


def _sheet_uris(ctx: NodeContext, data: dict[str, Any]) -> list[str]:
    """The contact sheets' s3:// URIs, from the upstream contact-sheet node (``sheetNode``)."""
    uris = data.get("sheet_uris")
    if not isinstance(uris, list) or not uris:
        alias = (ctx.config or {}).get("sheetNode") or "routing_contact_sheets"
        out = ctx.node_output(alias) or {}
        uris = out.get("sheet_uris")
    if not isinstance(uris, list) or not uris:
        raise ClassifyError("second_tier needs contact sheets: wire a contact-sheet node and set "
                            "'sheetNode' (or carry 'sheet_uris' into this node)")
    return [u for u in uris if isinstance(u, str) and u.startswith("s3://")]


def _transcript(ctx: NodeContext, data: dict[str, Any]) -> dict[str, Any]:
    """The transcription payload: the input if it carries one, else an upstream node by alias
    (``transcriptNode``). Read by alias because the second tier's primary input is the contact
    sheets, so it must not depend on which upstream happens to be primary."""
    if data.get("segments") or data.get("text"):
        return data
    alias = (ctx.config or {}).get("transcriptNode") or "routing_transcript"
    return ctx.node_output(alias) or data


def _second_tier_variables(ctx: NodeContext, evidence: dict[str, Any], data: dict[str, Any], sign) -> tuple[dict[str, Any], int]:
    sheet_uris = _sheet_uris(ctx, data)
    variables: dict[str, Any] = {"technical_facts": evidence.get("technical_facts") or "unknown"}
    for i, uri in enumerate(sheet_uris[:MAX_SHEETS], start=1):
        variables[f"sheet_{i}"] = sign(uri)
    has_audio = bool(evidence.get("has_audio"))
    variables["has_audio"] = has_audio
    if has_audio:
        excerpts, language = _transcript_excerpts(_transcript(ctx, data), evidence.get("audio_regions") or [])
        variables["transcript_excerpts"] = excerpts
        variables["audio_language"] = language
    return variables, len(sheet_uris)


def _facets(obj: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for facet in FACETS:
        try:
            conf = float(obj.get(f"{facet}_confidence"))
        except (TypeError, ValueError):
            conf = 0.0
        out[facet] = {"label": str(obj.get(facet) or "unknown"), "confidence": max(0.0, min(1.0, conf))}
    return out


def _prompt_version(result: dict[str, Any], ref: dict[str, str]) -> str:
    p = ((result.get("generation") or {}).get("prompt")) or {}
    return f"{p.get('slug') or p.get('promptId') or ref['promptId']}@{p.get('version', _binding(ref) or '?')}"


def _routing_value(facets: dict[str, dict[str, Any]], *, tier: str, status: str, model: Any,
                   evidence: dict[str, Any], prompt_version: str, language: str | None) -> dict[str, Any]:
    model_id = model.get("providerModelId") or model.get("aliasId") if isinstance(model, dict) else str(model)
    value = {
        "routingStatus": status,
        "routingTier": tier,
        "editorialDomain": facets["editorial_domain"]["label"],
        "editorialDomainConfidence": round(facets["editorial_domain"]["confidence"], 4),
        "programForm": facets["program_form"]["label"],
        "programFormConfidence": round(facets["program_form"]["confidence"], 4),
        "productionStage": facets["production_stage"]["label"],
        "productionStageConfidence": round(facets["production_stage"]["confidence"], 4),
        "routingModel": str(model_id),
        "routingQuestionSet": prompt_version,
        "routingPolicy": POLICY_VERSION,
        "routingEvidence": evidence.get("evidence_uri") or "",
    }
    if language:
        value["routingAudioLanguage"] = language
    return value


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    cfg = ctx.config or {}
    data = inputs.data or {}
    tier = cfg.get("tier") or "first_pass"
    if tier not in ("first_pass", "second_tier"):
        raise ClassifyError(f"tier must be first_pass or second_tier, got {tier!r}")
    prompt_ref = _prompt_ref(cfg)
    model = cfg.get("model") or DEFAULT_MODEL
    effort = cfg.get("reasoningEffort") or ("low" if tier == "first_pass" else "medium")
    threshold = float(cfg.get("escalationThreshold") if cfg.get("escalationThreshold") is not None else 0.95)
    evidence = _evidence(ctx, data)
    signer = _s3v4()
    sign = lambda uri: _presign(signer, uri)  # noqa: E731

    if tier == "first_pass":
        variables = _first_pass_variables(evidence, sign)
        frames_used = len(variables["frames"])
    else:
        variables, frames_used = _second_tier_variables(ctx, evidence, data, sign)

    request_input: dict[str, Any] = {"temperature": 0, "maxTokens": ANSWER_TOKENS}
    if effort and effort != "none":
        request_input["reasoning"] = {"effort": effort}
        request_input["maxTokens"] = REASONING_TOKENS
    result = ctx.models.invoke(model=model, input=request_input, mode="chat",
                               prompt={"type": "prompt_service", "promptRef": prompt_ref, "variables": variables},
                               metadata={"purpose": "content-routing", "tier": tier,
                                         **({"safetyChecker": False} if cfg.get("safetyChecker") is False else {})})
    try:
        ctx.record_model_invocation_from_result(result, prompt_id=prompt_ref["promptId"],
                                                prompt_alias=_binding(prompt_ref))
    except Exception:  # attribution must never fail the routing decision
        ctx.logger.warning("content-routing-classify: could not record model invocation")

    obj = ((result or {}).get("output") or {}).get("object")
    if not isinstance(obj, dict):
        usage = (result or {}).get("usage") or {}
        raise ClassifyError(f"{tier}: the model returned no answer object "
                            f"(outputTokens={usage.get('outputTokens')}, maxTokens={request_input['maxTokens']})")
    violations = ((result.get("diagnostics") or {}).get("schemaViolations")) or []
    facets = _facets(obj)
    confidence = min(facets["editorial_domain"]["confidence"], facets["program_form"]["confidence"])

    if tier == "first_pass":
        confident = confidence >= threshold and not violations
        routed_to = "accept" if confident else "escalate"
        status = "routed" if confident else "uncertain"
    else:
        if violations:
            raise ClassifyError(f"second_tier: the answer breaks the output contract: {violations[:3]}")
        routed_to = "final"
        status = "routed_escalated" if confidence >= float(cfg.get("finalThreshold") or 0.0) else "uncertain"

    routing = _routing_value(facets, tier=tier, status=status, model=model, evidence=evidence,
                             prompt_version=_prompt_version(result, prompt_ref),
                             language=variables.get("audio_language") or None)
    ctx.logger.info("content-routing-classify: decision",
                    extra={"tier": tier, "routed_to": routed_to, "domain": routing["editorialDomain"],
                           "form": routing["programForm"], "confidence": round(confidence, 3),
                           "violations": len(violations)})
    return NodeOutput(data={
        "asset_id": evidence.get("asset_id"),
        "routed_to": routed_to,
        "routing": routing,
        "facets": facets,
        "confidence": round(confidence, 4),
        "tier": tier,
        "frames_used": frames_used,
        "schema_violations": violations,
        "usage": result.get("usage"),
    })
