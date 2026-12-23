"""Validate Hour node handler (1.1.0: face checks, person-faces).

Report-only validation of a live hour that ``live-hour-interviews-incremental`` analysed
window by window. It compares the hour's settled
segments in pipeline state with a whole-hour reference and writes the diff; it changes no
entity, lane or segment.

**The reference.** ``reference: partition`` (default) partitions the whole hour once more
with the whole-hour prompt (``dialogue-interview-extraction-prompt``, the one the 1.1.0
hour pipeline uses) over the hour's transcript lane, read by range and labelled per
window exactly as ``export-segment-transcript`` labels it, so speaker ids compare. Each
cue carries an integer ``id``, which the prompt's evidence fields name. The call goes
through the Models Service as a queued job polled inside the step, and a placeholder
answer (``guard-partition-output``'s rules) is retried up to ``maxRetries`` times at
``retryReasoningEffort``: the whole-hour call on live input is the case that returned a
placeholder on most first attempts, and an identical retry has the same odds.

One such call is not a stable reference. Measured on a test deployment, identical whole-hour calls
over one hour answered 6 to 10 interviews, and on three of four hours no two of them met
the shadow tolerances against each other. So the step makes ``referenceSamples`` calls
(default 3, side by side) and takes their medoid, the sample that agrees most with the
others, as the reference; the samples' pairwise verdicts are reported beside it as the
reference's own noise.
``reference: lane`` compares with another producer's interview lane on the hour instead:
in the first rollout the hour pipeline's (``news-interview-lower-third-live-pipeline``,
``editorial.interviews`` by default), names as the reference while it
is still installed. That pipeline starts on the same completion event and writes its lane
minutes later, so the step first waits, at most ``referenceWaitSeconds`` and polling every
``LANE_POLL_SECONDS``, for the lane's history to hold a committed version; then it reads
the lane's rows. A lane still without one at the limit is reported ``unavailable`` (an hour
for which the hour pipeline found no interview writes nothing, by its ``skipIfEmpty``).

**The diff.** Back-to-back interviews, at most ``fuseGapSeconds`` (default 2) apart, are
fused on both sides first: where a model draws a line inside one conversation is the
least stable judgement of a partition. So are two interviews at most
``breakFuseSeconds`` (default 300) apart with at least two speakers in common, the same
interviewer and guest on either side of an ad break (a break does not end
an interview, and a different guest starts a new one). ``fuseGapSeconds`` and
``breakFuseSeconds`` 0 compare the segments as they are, and the unfused verdict is always
reported too (``diff_unfused``).
Interviews are matched one to one, largest IoU first; the report gives the
counts, each match's IoU, start and end offsets and participant overlap, the unmatched on
each side, and the verdict against the shadow tolerances (count within ±1, IoU ≥ 0.9,
starts within 30 s). It also lists the hour's dead-lettered actions. The report is the
artifact ``validate-hour.json``; its summary goes into ``hour.shadow.reference_diff``; a
verdict outside the tolerances emits ``LiveHourValidationDisagreement``. A reference that
cannot be had (a placeholder after the retries, a failed or slow job, no lane) is
reported as such, and the run still succeeds: this step never fails the hour.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import compare as c  # noqa: E402
from medialake_node_core.models_jobs import ModelsJobError, read_job_result  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["build_cues", "degenerate_reasons", "handler"]

logger = logging.getLogger(__name__)

HOUR_SLOT = "hour"
ARTIFACT_NAME = "validate-hour.json"
REFERENCES = ("partition", "lane")
DEFAULT_TRANSCRIPT = "audio.transcript"
DEFAULT_REFERENCE_LANE = "editorial.interviews"
DEFAULT_ALIAS = "^1"
DEFAULT_MAX_TOKENS = 40000
DEFAULT_MAX_RETRIES = 2
MAX_RETRIES = 3
#: Whole-hour calls whose medoid is the reference, and back-to-back interviews fused.
DEFAULT_SAMPLES = 3
MAX_SAMPLES = 5
DEFAULT_FUSE_GAP_SECONDS = 2.0
#: interviews at most this far apart with the same interviewer and guest
#: are one interview across an ad break, on both sides.
DEFAULT_BREAK_FUSE_SECONDS = 300.0
DEFAULT_MIN_COVERAGE = 0.5
_EFFORTS = ("none", "low", "medium", "high")
_RETRY_EFFORTS = ("same", *_EFFORTS)
#: Poll cadence, and the budget for every attempt together inside the 900 s step.
POLL_SECONDS = 5.0
BUDGET_SECONDS = 780.0
_TERMINAL_OK = frozenset({"completed", "succeeded"})
_TERMINAL_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})
DEFAULT_HOUR_MS = 3_600_000
#: ``reference: lane``: the default and the longest wait for the reference lane's first
#: committed version (the 900 s step less margin), and the poll cadence.
DEFAULT_REFERENCE_WAIT_SECONDS = 780.0
MAX_REFERENCE_WAIT_SECONDS = 840.0
LANE_POLL_SECONDS = 20.0
#: History outcomes that are on the lane's production alias.
_COMMITTED = frozenset({"production", "promoted"})

#: Indirected so tests run on a fake clock.
_sleep = time.sleep
_monotonic = time.monotonic


#: 1.1.0: the hour-faces document (read only) and the lane its appearances step writes.
FACES_SLOT = "faces"
FACES_LANE = "appearances.people"
FACE_INTERVAL_MS = 2000

def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _number(config: dict[str, Any], name: str, default: float, low: float, high: float) -> float:
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise NodePermanentError(f"{name} must be a number; got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {raw!r}") from None
    if not low <= value <= high:
        raise NodePermanentError(f"{name} must be from {low:g} to {high:g}; got {raw!r}")
    return value


def _choice(config: dict[str, Any], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = _text(config.get(name)) or default
    if value not in allowed:
        raise NodePermanentError(f"{name} must be one of {list(allowed)}; got {value!r}")
    return value


# ---------------------------------------------------------------- the transcript


def fmt_hms(ms: int) -> str:
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _rational_ms(value: Any) -> int | None:
    if isinstance(value, dict):
        try:
            return round(float(value.get("value")) / float(value.get("rate") or 1.0) * 1000)
        except (TypeError, ValueError):
            return None
    return None


def build_cues(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The hour's transcript lane as prompt cues, labelled per window, each with an ``id``.

    ``export-segment-transcript`` 1.0.0's ``speakerScope: window`` labels (the run that
    wrote a row, ordinal in time order of each run's first row), so speaker ids compare
    with the incremental state's.
    """
    timed: list[tuple[int, int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        time_range = row.get("timeRange") or {}
        start = _rational_ms(time_range.get("start_time"))
        duration = _rational_ms(time_range.get("duration"))
        text = str((row.get("payload") or {}).get("label") or "").strip()
        if start is None or duration is None or duration <= 0 or start < 0 or not text:
            continue
        timed.append((start, start + duration, row))
    timed.sort(key=lambda item: (item[0], item[1]))
    ordinals: dict[str, int] = {}
    for _, _, row in timed:
        key = row.get("createdByRunId") or (
            None if row.get("chunk") is None else f"chunk:{row['chunk']}"
        )
        if key and key not in ordinals:
            ordinals[key] = len(ordinals) + 1
    width = max(2, len(str(len(ordinals))))
    cues = []
    for index, (start, end, row) in enumerate(timed):
        payload = row.get("payload") or {}
        speaker = str(payload.get("speaker") or "").strip()
        key = row.get("createdByRunId") or (
            None if row.get("chunk") is None else f"chunk:{row['chunk']}"
        )
        if speaker and key:
            speaker = f"w{ordinals[key]:0{width}d}_{speaker}"
        cues.append(
            {
                "id": index,
                "start_time": fmt_hms(start),
                "end_time": fmt_hms(end),
                "speaker_id": speaker,
                "text": str(payload.get("label")).strip(),
            }
        )
    return cues


# ---------------------------------------------------------------- placeholder check


def _seconds(value: Any) -> float | None:
    ms = c.parse_ms(value)
    return None if ms is None else ms / 1000.0


def degenerate_reasons(analysis: Any, cues: list[dict[str, Any]], min_coverage: float) -> list[str]:
    """``guard-partition-output`` 1.1.0's rules: why a partition answer is a placeholder."""
    parsed = analysis
    if isinstance(analysis, str):
        try:
            parsed = json.loads(analysis)
        except ValueError:
            return ["not_a_json_object"]
    if not isinstance(parsed, dict):
        return ["not_a_json_object"]
    segments = parsed.get("segments")
    if not isinstance(segments, list):
        return ["segments_missing"]
    if not segments:
        return ["segments_empty"]
    reasons: list[str] = []
    intervals: list[tuple[float, float]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            reasons.append("segment_not_an_object")
            continue
        s, e = _seconds(segment.get("start_time")), _seconds(segment.get("end_time"))
        if s is None or e is None:
            reasons.append("unparseable_time")
            continue
        if e <= s:
            reasons.append("end_not_after_start")
            continue
        intervals.append((s, e))
    if not reasons and cues and min_coverage > 0:
        low = min(_seconds(x["start_time"]) or 0.0 for x in cues)
        high = max(_seconds(x["end_time"]) or 0.0 for x in cues)
        if high > low:
            covered, cursor = 0.0, low
            for s, e in sorted(intervals):
                s, e = max(s, cursor), min(e, high)
                if e > s:
                    covered += e - s
                    cursor = e
            if covered / (high - low) < min_coverage:
                reasons.append("low_coverage")
    return list(dict.fromkeys(reasons))


# ---------------------------------------------------------------- the reference call



def _prompt_ref_body(prompt_id: str, binding: str) -> dict[str, str]:
    """The ``promptRef`` the Models service compiles: id plus exactly one of version, range, label."""
    if re.fullmatch(r"\d+\.\d+\.\d+", binding):
        return {"promptId": prompt_id, "version": binding}
    if re.fullmatch(r"\^\d+(\.\d+){0,2}", binding):
        return {"promptId": prompt_id, "range": binding}
    return {"promptId": prompt_id, "label": binding}


def _prompt_ref(config: dict[str, Any]) -> tuple[str, str]:
    prompt = config.get("prompt")
    prompt_id = prompt.get("promptId") if isinstance(prompt, dict) else None
    if not prompt_id or "{{" in str(prompt_id):
        raise NodePermanentError("prompt must reference the whole-hour prompt by promptId")
    alias = DEFAULT_ALIAS
    if isinstance(prompt, dict):
        # The binding: an exact version, a label, or a major range; never a moving alias.
        for key in ("version", "label", "range"):
            value = prompt.get(key)
            if isinstance(value, str) and value.strip():
                alias = value.strip()
                break
    return str(prompt_id), alias


def _request_input(max_tokens: int, effort: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if max_tokens > 0:
        out["maxTokens"] = max_tokens
    if effort != "none":
        out["reasoning"] = {"effort": effort}
    return out


def _answer_text(result: dict[str, Any]) -> str:
    messages = (result.get("output") or {}).get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    return content if isinstance(content, str) else str(content)


class ReferenceUnavailable(Exception):
    """The reference call failed or ran out of time: reported, never raised past the step."""


def _wait(ctx: NodeContext, job_id: str, deadline: float) -> dict[str, Any]:
    status = "queued"
    while True:
        job = ctx.models.get_job(job_id)
        status = str(job.get("status") or status).strip().lower()
        if status in _TERMINAL_OK:
            try:
                return read_job_result(ctx.http, job)
            except ModelsJobError as exc:
                raise ReferenceUnavailable(str(exc)) from exc
        if status in _TERMINAL_FAILED:
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            raise ReferenceUnavailable(f"job {job_id} finished as {status!r} ({error.get('code')})")
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise ReferenceUnavailable(f"job {job_id} did not finish within the step's budget")
        _sleep(min(POLL_SECONDS, remaining))


def _submit(
    ctx: NodeContext,
    config: dict[str, Any],
    prompt_id: str,
    alias: str,
    slots: dict[str, Any],
    max_tokens: int,
    effort: str,
    attempt: int,
) -> tuple[str, dict[str, Any] | None]:
    submitted = ctx.models.invoke(
        model=config["model"],
        input=_request_input(max_tokens, effort),
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": _prompt_ref_body(prompt_id, alias),
            "variables": slots,
        },
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            "attempt": attempt,
        },
        async_=True,
    )
    job_id = _text(submitted.get("jobId"))
    body = submitted if not job_id and submitted.get("output") else None
    if body is None and not job_id:
        raise ReferenceUnavailable("the Models Service accepted the call without a jobId")
    return job_id, body


def reference_partition(
    ctx: NodeContext, config: dict[str, Any], cues: list[dict[str, Any]], hour_ms: int, log: Any
) -> tuple[list[list[dict[str, Any]]] | None, dict[str, Any]]:
    """Up to ``referenceSamples`` good whole-hour partitions (their segments), or ``None``.

    The samples are submitted together, so they run side by side. A placeholder answer is
    replaced by a retry at ``retryReasoningEffort``, up to ``maxRetries`` per sample. A
    failed job ends the call when no sample is good yet; otherwise the good ones are used.
    """
    prompt_id, alias = _prompt_ref(config)
    if not config.get("model"):
        raise NodePermanentError("model is required for the whole-hour reference")
    if ctx.models is None:
        raise RuntimeError("validate-hour: ctx.models is required")
    max_tokens = int(_number(config, "maxTokens", DEFAULT_MAX_TOKENS, 0, 200_000))
    first = _choice(config, "reasoningEffort", _EFFORTS, "low")
    retry = _choice(config, "retryReasoningEffort", _RETRY_EFFORTS, "high")
    retry = first if retry == "same" else retry
    max_retries = int(_number(config, "maxRetries", DEFAULT_MAX_RETRIES, 0, MAX_RETRIES))
    samples = int(_number(config, "referenceSamples", DEFAULT_SAMPLES, 1, MAX_SAMPLES))
    min_coverage = _number(config, "minCoverageFraction", DEFAULT_MIN_COVERAGE, 0, 1)
    slots = {
        "transcript": json.dumps(cues, ensure_ascii=False, separators=(",", ":")),
        "chunk_start_time": cues[0]["start_time"],
        "chunk_end_time": cues[-1]["end_time"],
        "total_duration": fmt_hms(hour_ms),
        "transcript_duration": fmt_hms(
            (c.parse_ms(cues[-1]["end_time"]) or 0) - (c.parse_ms(cues[0]["start_time"]) or 0)
        ),
    }
    deadline = _monotonic() + BUDGET_SECONDS
    report: dict[str, Any] = {
        "attempts": 0,
        "attempt_efforts": [],
        "degenerate_reasons": [],
        "samples_requested": samples,
    }
    max_attempts = samples * (max_retries + 1)
    good: list[list[dict[str, Any]]] = []
    while len(good) < samples and report["attempts"] < max_attempts:
        wave: list[tuple[int, str, str, dict[str, Any] | None]] = []
        for _ in range(min(samples - len(good), max_attempts - report["attempts"])):
            report["attempts"] += 1
            attempt = report["attempts"]
            effort = first if attempt <= samples else retry
            report["attempt_efforts"].append(effort)
            job_id, body = _submit(
                ctx, config, prompt_id, alias, slots, max_tokens, effort, attempt
            )
            wave.append((attempt, effort, job_id, body))
        for attempt, effort, job_id, body in wave:
            try:
                body = body if body is not None else _wait(ctx, job_id, deadline)
            except ReferenceUnavailable as exc:
                if not good:
                    raise
                report.setdefault("errors", []).append({"attempt": attempt, "error": str(exc)})
                return good, report
            ctx.record_model_invocation_from_result(body, prompt_id=prompt_id, prompt_alias=alias)
            answer = _answer_text(body)
            reasons = degenerate_reasons(answer, cues, min_coverage)
            if not reasons:
                good.append(json.loads(answer).get("segments") or [])
                continue
            report["degenerate_reasons"].append({"attempt": attempt, "reasons": reasons})
            log.warning(
                "validate-hour: placeholder reference partition",
                extra={"attempt": attempt, "reasons": reasons, "reasoning_effort": effort},
            )
    return (good or None), report


def consensus(
    samples: list[list[dict[str, Any]]],
    fuse_gap_ms: int,
    tolerances: dict[str, Any],
    break_ms: int = 0,
) -> tuple[list[c.Span], dict[str, Any]]:
    """The medoid sample's interviews (fused) and how much the samples agree with each other.

    One whole-hour call is not a stable reference: identical calls over one hour answered
    6 to 10 interviews, and no two of them met the shadow tolerances against each other on
    three of four measured hours. The sample that agrees most with the rest is the
    reference; the pairwise verdicts are the reference's own noise, reported beside it.
    """
    fused = [
        c.fuse(c.partition_interviews(segments), fuse_gap_ms, break_ms) for segments in samples
    ]
    best, scores = c.medoid(fused)
    pairs = [
        c.compare(a, b, **tolerances)["within_tolerance"]
        for i, a in enumerate(fused)
        for b in fused[i + 1 :]
    ]
    return fused[best], {
        "samples": len(samples),
        "sample_interviews": [len(s) for s in fused],
        "sample_scores": scores,
        "medoid": best,
        "self_agreement": {"pairs": len(pairs), "within_tolerance": sum(pairs)},
    }


def _committed(items: list[dict[str, Any]]) -> bool:
    for item in items:
        if not isinstance(item, dict):
            continue
        outcome = item.get("outcome") or ("production" if item.get("kind") == "append" else None)
        if outcome in _COMMITTED:
            return True
    return False


def reference_lane(
    ctx: NodeContext, namespace: str, hour_asset_id: str, hour_ms: int, wait_seconds: float
) -> tuple[list[c.Span], dict[str, Any]]:
    """The reference lane's interviews once it holds a committed version.

    Raises :class:`ReferenceUnavailable` when none appears within ``wait_seconds``.
    """
    started = _monotonic()
    checks = 0
    while True:
        checks += 1
        try:
            history = [
                *ctx.assets.list_segment_versions(hour_asset_id, namespace, appends=False),
                *ctx.assets.list_segment_versions(hour_asset_id, namespace, appends=True),
            ]
        except RuntimeError as exc:
            raise ReferenceUnavailable(f"the {namespace} history could not be read: {exc}") from exc
        waited = _monotonic() - started
        if _committed(history):
            break
        remaining = wait_seconds - waited
        if remaining <= 0:
            raise ReferenceUnavailable(
                f"{namespace} had no committed version on the hour within {wait_seconds:g} s"
            )
        _sleep(min(LANE_POLL_SECONDS, remaining))
    rows = ctx.assets.list_segments(hour_asset_id, namespace, from_ms=0, to_ms=hour_ms)
    return c.lane_interviews(rows), {"lane_checks": checks, "lane_waited_seconds": round(waited, 3)}


# ---------------------------------------------------------------- handler


def _intervals_ms(rows: list[dict[str, Any]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for row in rows or []:
        time_range = row.get("timeRange") or {}
        start = _rational_ms(time_range.get("start_time") or time_range.get("startTime"))
        duration = _rational_ms(time_range.get("duration"))
        if start is not None and duration is not None and duration > 0:
            out.append((start, start + duration))
    return sorted(out)


def _covered_ms(spans: list[tuple[int, int]]) -> int:
    total, end = 0, -1
    for start, stop in spans:
        if stop <= end:
            continue
        total += stop - max(start, end)
        end = stop
    return total


def face_checks(ctx: NodeContext, scope: Any, hour_asset_id: str, hour_ms: int, log: Any) -> dict[str, Any]:
    """The hour's face checks (1.1.0, person-faces), from the ``hour-faces`` document.

    Report only, never a failure: ``hour_faces`` (hour faces seen), ``on_screen_ms`` (the
    union of their presence), ``lane_rows`` and ``lane_ms`` (what ``appearances.people``
    holds), ``lane_coverage`` (``lane_ms / on_screen_ms`` of faces with rows), and
    ``collection_open`` (the document still names a collection and is not sealed: at this
    point in the close path the seal has not run yet, so ``true`` is expected).
    """
    try:
        current = scope.get(FACES_SLOT)
    except Exception as exc:  # noqa: BLE001 - a report never fails on its face part
        log.warning("validate-hour: the hour-faces document could not be read", extra={"error": str(exc)})
        return {"status": "unavailable"}
    doc = dict(current.value) if current is not None and current.value else {}
    if not doc.get("assignment_id"):
        return {"status": "absent", "hour_faces": 0, "lane_rows": 0, "collection_open": False}
    faces = doc.get("faces") or {}
    presence: list[tuple[int, int]] = []
    for entry in faces.values():
        for first, last in entry.get("frames") or []:
            presence.append((int(first), int(last) + FACE_INTERVAL_MS))
    try:
        rows = ctx.assets.list_segments(hour_asset_id, FACES_LANE, from_ms=0, to_ms=hour_ms)
    except Exception as exc:  # noqa: BLE001
        log.warning("validate-hour: the appearances lane could not be read", extra={"error": str(exc)})
        rows = None
    on_screen = _covered_ms(sorted(presence))
    lane_ms = _covered_ms(_intervals_ms(rows or [])) if rows is not None else None
    return {
        "status": "sealed" if doc.get("sealed") else "ok",
        "assignment_id": doc.get("assignment_id"),
        "hour_faces": len(faces) if faces else len(doc.get("face_people") or {}),
        "named_faces": sum(1 for p in (doc.get("face_people") or {}).values() if (p or {}).get("personId")),
        "speaker_faces": len(doc.get("speaker_faces") or {}),
        "on_screen_ms": on_screen,
        "lane_rows": None if rows is None else len(rows),
        "lane_ms": lane_ms,
        "lane_coverage": (round(lane_ms / on_screen, 4) if on_screen and lane_ms is not None else None),
        "covered_until_ms": doc.get("covered_until_ms"),
        "gaps": len(doc.get("gaps") or []),
        "collection_open": bool(doc.get("collection_id")) and not doc.get("sealed"),
    }


def _emf(ctx: NodeContext, name: str, value: int, **properties: Any) -> None:
    """One CloudWatch embedded-metric document on stdout (the logger would wrap it)."""
    document = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Nodes"),
                    "Dimensions": [["NodeId"]],
                    "Metrics": [{"Name": name, "Unit": "Count"}],
                }
            ],
        },
        "NodeId": ctx.node_id or "validate-hour",
        "pipeline_id": ctx.pipeline_id,
        **properties,
        name: value,
    }
    sys.stdout.write(json.dumps(document, default=str) + "\n")


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Compare the hour's incremental segments with a whole-hour reference; report only."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    ref_mode = _choice(config, "reference", REFERENCES, "partition")
    count_tolerance = int(_number(config, "countTolerance", 1, 0, 50))
    min_iou = _number(config, "minIoU", 0.9, 0, 1)
    start_tolerance_ms = int(_number(config, "startToleranceSeconds", 30, 0, 3600) * 1000)
    fuse_gap_ms = int(_number(config, "fuseGapSeconds", DEFAULT_FUSE_GAP_SECONDS, 0, 60) * 1000)
    break_ms = int(_number(config, "breakFuseSeconds", DEFAULT_BREAK_FUSE_SECONDS, 0, 1800) * 1000)
    tolerances = {
        "count_tolerance": count_tolerance,
        "min_iou": min_iou,
        "start_tolerance_ms": start_tolerance_ms,
    }
    if ctx.assets is None:
        raise RuntimeError("validate-hour: ctx.assets is required")

    scope = ctx.state.pipeline()
    current = scope.get(HOUR_SLOT)
    if current is None:
        raise NodePermanentError("validate-hour: no hour document to validate")
    hour = current.value
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    hour_ms = int(hour.get("hour_end_ms") or DEFAULT_HOUR_MS)

    reference: list[c.Span] | None = None
    reference_unfused: list[c.Span] | None = None
    agreement: dict[str, Any] | None = None
    call: dict[str, Any] = {"attempts": 0, "attempt_efforts": [], "degenerate_reasons": []}
    status = "ok"
    detail = ""
    try:
        if ref_mode == "lane":
            namespace = _text(config.get("referenceLane")) or DEFAULT_REFERENCE_LANE
            wait = _number(
                config,
                "referenceWaitSeconds",
                DEFAULT_REFERENCE_WAIT_SECONDS,
                0,
                MAX_REFERENCE_WAIT_SECONDS,
            )
            reference, waited = reference_lane(ctx, namespace, hour_asset_id, hour_ms, wait)
            reference_unfused = reference
            reference = c.fuse(reference, fuse_gap_ms, break_ms)
            call.update(waited)
        else:
            namespace = _text(config.get("transcriptLane")) or DEFAULT_TRANSCRIPT
            cues = build_cues(
                ctx.assets.list_segments(hour_asset_id, namespace, from_ms=0, to_ms=hour_ms)
            )
            if not cues:
                status, detail = "unavailable", "the hour has no transcript"
            else:
                samples, call = reference_partition(ctx, config, cues, hour_ms, log)
                if samples is None:
                    status, detail = "degenerate", "placeholder after every retry"
                else:
                    reference, agreement = consensus(samples, fuse_gap_ms, tolerances, break_ms)
                    reference_unfused = c.partition_interviews(samples[agreement["medoid"]])
    except ReferenceUnavailable as exc:
        status, detail = "unavailable", str(exc)

    incremental_unfused = c.state_interviews(hour)
    incremental = c.fuse(incremental_unfused, fuse_gap_ms, break_ms)
    if reference is not None:
        # on the reference side too: its window speaker ids cannot say who is
        # talking, so it is aligned to the live hour's guest changes and joined breaks.
        reference = c.align_to_d14(reference, incremental, break_ms, c.state_breaks(hour))
    diff = c.compare(incremental, reference, **tolerances) if reference is not None else None
    diff_unfused = (
        c.compare(incremental_unfused, reference_unfused, **tolerances)
        if reference_unfused is not None
        else None
    )
    failed = list((hour.get("outbox") or {}).get("failed") or [])
    faces = face_checks(ctx, scope, hour_asset_id, hour_ms, log)
    report = {
        "schema": "validate-hour/1",
        "hour_asset_id": hour_asset_id,
        "source_asset_id": hour.get("source_asset_id"),
        "validated_at": _now(),
        "reference": {
            "kind": ref_mode,
            "status": status,
            "detail": detail,
            "fuse_gap_ms": fuse_gap_ms,
            "break_fuse_ms": break_ms,
            **call,
            **({"consensus": agreement} if agreement else {}),
        },
        "diff": diff,
        "diff_unfused": diff_unfused,
        "dead_lettered": [
            {k: a.get(k) for k in ("id", "kind", "attempts", "last_error")} for a in failed
        ],
        "faces": faces,
    }
    uri = ctx.save_artifact(
        ARTIFACT_NAME, json.dumps(report, ensure_ascii=False).encode("utf-8"), "application/json"
    )
    summary = {
        "reference": ref_mode,
        "reference_status": status,
        "validated_at": report["validated_at"],
        "report_uri": uri,
        "within_tolerance": None if diff is None else diff["within_tolerance"],
        "incremental_interviews": len(incremental),
        "reference_interviews": None if diff is None else diff["reference_interviews"],
        "count_delta": None if diff is None else diff["count_delta"],
        "mean_iou": None if diff is None else diff["mean_iou"],
        "min_iou": None if diff is None else diff["min_iou"],
        "max_start_offset_ms": None if diff is None else diff["max_start_offset_ms"],
        "reference_attempts": call["attempts"],
        "reference_samples": 0 if agreement is None else agreement["samples"],
        "within_tolerance_unfused": (
            None if diff_unfused is None else diff_unfused["within_tolerance"]
        ),
        "faces": faces,
    }

    def record(value: dict[str, Any] | None) -> Any:
        if value is None:
            raise NodePermanentError("validate-hour: the hour document is gone")
        shadow = dict(value.get("shadow") or {})
        shadow["reference_diff"] = summary
        return {**value, "shadow": shadow}

    scope.update(HOUR_SLOT, record)
    disagreement = diff is not None and not diff["within_tolerance"]
    if disagreement:
        _emf(ctx, "LiveHourValidationDisagreement", 1, hour_asset_id=hour_asset_id)
    log.info("validate-hour: reported", extra={"hour_asset_id": hour_asset_id, **summary})
    return NodeOutput(
        data={
            **summary,
            "hour_asset_id": hour_asset_id,
            "disagreement": disagreement,
            "dead_lettered_count": len(failed),
            "attempt_efforts": call["attempt_efforts"],
        }
    )
