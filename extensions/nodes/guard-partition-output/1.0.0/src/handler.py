"""Guard Partition Output node handler (1.3.1).

**Coverage is measured over the cues' own time (1.3.1).** 1.3.0 measured it over the
span from the first cue to the last, so a stretch with no cue in it counted against the
answer, and a partition that covered every cue around a silent gap was retried until it
was accepted below the minimum. Each answer's coverage is now the share of the cues'
time its segments cover (:func:`coverage_fraction`).

**Reads the submitted job itself (1.3.0).** The node may take the partition step's job
handle (``analyze-text`` with ``async: true``, no wait or collect step between them) and
poll that job every :data:`FIRST_POLL_SECONDS`. A finished job is read and checked as
the collect step's answer was. A job that FAILED (the Models Service answered
``INTERNAL_ERROR``, for one, when the model's answer was stopped by its content filter)
counts as a degenerate answer (``job_failed``) and is retried like a placeholder. Behind
a Wait For Async Job a failed job failed the window run before this step ran: on a test deployment
two window runs failed that way with no retry. An answer in ``analyze-text``'s shape is
checked as in 1.2.0.

**Raced retry efforts (1.2.0).** ``retryReasoningEffort`` may name several efforts,
comma-separated (``medium,high``). A retry round then submits one job per effort at once
and keeps the first answer that is not degenerate; a degenerate or failed job is dropped
and the round waits for the others. Only when every job of the round is unusable does the
round count as one degenerate attempt. One effort behaves exactly as 1.1.0. A live hour's
high-effort retry took up to 70 s after a long open interview tail, on the window run's
critical path; a medium answer usually comes back sooner, and the high one still covers a
medium placeholder, so a round never waits longer than the high-effort retry alone.

Checks a transcript partition a model returned, re-runs the model call when the answer
is a placeholder, and fails the step when retries run out, so a run cannot succeed with
no interviews because one sampling came back empty.

**Why it exists.** A live hour's partition once came back as one segment with ``"x"`` in
every field. The prompt's output contract allows that (``start_time`` and ``end_time``
are strings of at least one character), ``normalize-partition`` snapped the unparseable
bounds to the hour's edges, and the run succeeded with 0 interviews; a replay of the same
event wrote 8. Nothing downstream can tell a placeholder from a real answer, so the check
sits between the collect step and ``normalize-partition``.

**Degenerate.** The answer (``analysis``, the model's JSON as text) is degenerate when:

- it is not a JSON object, or ``segments`` is missing, not a list, or empty;
- any segment's ``start_time`` or ``end_time`` does not parse as a time
  (``hh:mm:ss(.sss)`` or a bare number of seconds, ``normalize-partition``'s rule);
- any segment ends at or before its start;
- the segments cover less than ``minCoverageFraction`` of the cues' time (the union of
  the ``cues`` intervals; 1.3.0 used the span from the first cue's start to the last
  cue's end).

**Retry.** With ``retryOnDegenerate`` on, the node submits the same request again as a
queued Models Service job (prompt, model, slots, ``maxTokens``, ``reasoningEffort`` as
the submit step sends them) and polls it, up to ``maxRetries`` times. This node's instance
id keys the Models Service's idempotency header, so a retry is a fresh sampling, not the
submit step's cached job. Pipelines have no loop construct and a Step Functions retry
would re-read the same finished job, which is why the retry lives in this step.

**Retry effort (1.1.0).** ``retryReasoningEffort`` sets the reasoning effort of the
retries only; the first answer keeps the partition step's ``reasoningEffort``. A
placeholder is the model choosing not to plan: at effort ``low`` Claude Sonnet 5.5 sometimes
writes the smallest object the schema allows (about 90 output tokens in 3-6 s), and an
identical retry has the same odds (one live hour failed 3 of 3 identical attempts, and 5 of
5 direct calls). The same request at ``high`` returned a real 20-segment partition. So the
cheap attempt stays cheap, and only a rejected answer pays for the higher effort. ``same``
(the default) sends the retries at ``reasoningEffort``, which is 1.0.0's request exactly.
Each attempt's effort is reported in ``attempt_efforts``.

**Outcome.** A good answer (first or retried) is emitted in ``analyze-text``'s output
shape, so ``normalize-partition`` reads it unchanged, plus ``attempts``, ``retried`` and
``degenerate_reasons``. Degenerate after the last retry, with retry off, or a retried job
that does not finish within the step's budget: ``NodePermanentError``, so the run fails
visibly and writes nothing. 1.3.0: when every answer was well-formed and only fell short
of ``minCoverageFraction`` (an ad break the model does not segment; normalize-partition
fills the holes), the best-covering one is kept instead (``accepted_below_coverage``),
unless ``acceptLowCoverageLastResort`` is off. The partition step's own job is given
:data:`FIRST_JOB_BUDGET_SECONDS` and a raced round :data:`ROUND_BUDGET_SECONDS`; one
that does not finish counts as a rejected attempt (``job_timeout``) and is retried.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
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

from medialake_node_core.models_jobs import (  # noqa: E402
    MODELS_EVENT_SOURCE,
    ModelsJobError,
    read_job_result,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["degenerate_reasons", "handler"]

logger = logging.getLogger(__name__)

LIST_KEY = "segments"
START_FIELD = "start_time"
END_FIELD = "end_time"
#: Cue fields, as ``load-output`` writes them.
CUE_START = "start_time"
CUE_END = "end_time"

DEFAULT_MAX_RETRIES = 2
MAX_RETRIES = 3
DEFAULT_MIN_COVERAGE = 0.5
DEFAULT_MAX_TOKENS = 4096
DEFAULT_ALIAS = "^1"
_REASONING_EFFORTS = ("low", "medium", "high")
#: ``retryReasoningEffort`` values: ``same`` repeats ``reasoningEffort`` (1.0.0).
_RETRY_EFFORTS = ("same", "none", *_REASONING_EFFORTS)

#: Poll cadence for a retried job, and the wall-clock budget for every retry together.
#: The node's Lambda runs 900 s and the middleware's timeout guard fires shortly before
#: that, so the budget stays well inside it and an overrun is this node's own failure.
#: A partition job measured 30.7 s, so the default two retries fit with a wide margin.
POLL_SECONDS = 5.0
RETRY_BUDGET_SECONDS = 780.0
#: 1.3.0: poll cadence for the partition step's own job, which is on the window run's
#: critical path (a partition job measured 8-18 s), and the budget for it. The retries
#: keep their own budget after it.
FIRST_POLL_SECONDS = 1.0
#: A partition job measured 8-25 s on two live hours; one that has not finished in 90 s
#: is stuck (one ran past 300 s and held its group's flight for 5 min 21 s), so it is
#: given up and retried like a failed job (``job_timeout``).
FIRST_JOB_BUDGET_SECONDS = 90.0
#: A raced retry round that has no usable answer after this long counts as one
#: degenerate attempt (``job_timeout``) instead of waiting out the whole retry budget.
ROUND_BUDGET_SECONDS = 90.0
#: 1.3.0: the first job and the retries together stay inside this, under the Lambda's 900 s.
STEP_BUDGET_SECONDS = 840.0

_TERMINAL_OK = frozenset({"completed", "succeeded"})
_TERMINAL_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})

#: Indirected so tests run on a fake clock.
_sleep = time.sleep
_monotonic = time.monotonic

_HMS = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")


def _seconds(value: Any) -> float | None:
    """``hh:mm:ss(.sss)`` or a bare number as seconds; ``None`` when it does not parse.

    The rule ``normalize-partition`` 1.2.0 snaps with, so what passes here is what it can
    place on a cue.
    """
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    m = _HMS.match(text)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number == number else None  # NaN does not parse


def _as_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _speech(cues: Any) -> list[tuple[float, float]] | None:
    """The cues' own time as disjoint ``(start, end)`` intervals, in seconds (1.3.1).

    ``None`` when no cue parses. 1.3.0 measured coverage over the span from the first
    cue's start to the last cue's end, so a stretch with no cue in it (a break whose
    audio the transcript has no words for) counted as time the partition left
    uncovered. A live window whose 128 s of cues held a 67 s silent gap was answered
    three times with partitions covering every cue, each rejected as ``low_coverage``
    (0.47), and the two raced retry rounds held the window run 34 s past its bound.
    """
    rows = _as_json(cues)
    if not isinstance(rows, list):
        return None
    spans: list[tuple[float, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        s, e = _seconds(row.get(CUE_START)), _seconds(row.get(CUE_END))
        if s is None or e is None or e <= s:
            continue
        spans.append((s, e))
    merged: list[tuple[float, float]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged or None


def _covered(intervals: list[tuple[float, float]], low: float, high: float) -> float:
    """Seconds of ``[low, high]`` the union of ``intervals`` covers."""
    total = 0.0
    cursor = low
    for s, e in sorted(intervals):
        s, e = max(s, cursor), min(e, high)
        if e > s:
            total += e - s
            cursor = e
    return total


def _speech_covered(
    intervals: list[tuple[float, float]], speech: list[tuple[float, float]]
) -> float:
    """The share of the cues' time (``speech``) the union of ``intervals`` covers."""
    total = sum(e - s for s, e in speech)
    if total <= 0:
        return 1.0
    return sum(_covered(intervals, s, e) for s, e in speech) / total


def coverage_fraction(analysis: Any, cues: Any) -> float:
    """The share of the cues' time the answer's well-formed segments cover; 1.0 when no
    cue parses, 0.0 when the answer is not a partition."""
    parsed = _as_json(analysis)
    segments = parsed.get(LIST_KEY) if isinstance(parsed, dict) else None
    if not isinstance(segments, list):
        return 0.0
    speech = _speech(cues)
    if speech is None:
        return 1.0
    intervals: list[tuple[float, float]] = []
    for segment in segments:
        if isinstance(segment, dict):
            s, e = _seconds(segment.get(START_FIELD)), _seconds(segment.get(END_FIELD))
            if s is not None and e is not None and e > s:
                intervals.append((s, e))
    return _speech_covered(intervals, speech)


def degenerate_reasons(analysis: Any, cues: Any, min_coverage: float) -> list[str]:
    """Why the partition is not usable; empty when it is."""
    parsed = _as_json(analysis)
    if not isinstance(parsed, dict):
        return ["not_a_json_object"]
    segments = parsed.get(LIST_KEY)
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
        s, e = _seconds(segment.get(START_FIELD)), _seconds(segment.get(END_FIELD))
        if s is None or e is None:
            reasons.append("unparseable_time")
            continue
        if e <= s:
            reasons.append("end_not_after_start")
            continue
        intervals.append((s, e))
    speech = _speech(cues)
    # Coverage is measured only over well-formed segments; a malformed one is reason enough.
    if (
        not reasons
        and speech is not None
        and min_coverage > 0
        and _speech_covered(intervals, speech) < min_coverage
    ):
        reasons.append("low_coverage")
    # One entry per kind, in the order found.
    return list(dict.fromkeys(reasons))


# ---------------------------------------------------------------------------- config


def _bool(value: Any, name: str, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise NodePermanentError(f"{name} must be true or false; got {value!r}")


def _number(value: Any, name: str, default: float, low: float, high: float) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise NodePermanentError(f"{name} must be a number; got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {value!r}") from None
    if not low <= number <= high:
        raise NodePermanentError(f"{name} must be from {low:g} to {high:g}; got {value!r}")
    return number


def _max_tokens(config: dict[str, Any]) -> int | None:
    """``analyze-text`` 1.2.3's rule: blank is the default, 0 lets the provider decide."""
    raw = config.get("maxTokens")
    if raw is None or raw == "":
        return DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOKENS
    return value if value > 0 else None


def _first_effort(config: dict[str, Any]) -> str:
    """``reasoningEffort`` as ``analyze-text`` 1.2.3 reads it; blank is ``none``."""
    effort = config.get("reasoningEffort")
    if effort in (None, ""):
        return "none"
    if effort != "none" and effort not in _REASONING_EFFORTS:
        raise NodePermanentError(
            f"reasoningEffort must be one of none, low, medium or high; got {effort!r}"
        )
    return str(effort)


def _retry_efforts(config: dict[str, Any]) -> list[str]:
    """The efforts a retry round is sent with: ``retryReasoningEffort`` (1.2.0: one or a
    comma-separated list, raced), else the first one."""
    raw = config.get("retryReasoningEffort")
    if isinstance(raw, list):
        values = [str(v).strip() for v in raw]
    else:
        values = [v.strip() for v in ("same" if raw in (None, "") else str(raw)).split(",")]
    values = [v for v in values if v] or ["same"]
    out: list[str] = []
    for value in values:
        if value not in _RETRY_EFFORTS:
            raise NodePermanentError(
                "retryReasoningEffort must be one of same, none, low, medium or high, or a "
                f"comma-separated list of them; got {raw!r}"
            )
        effort = _first_effort(config) if value == "same" else value
        if effort not in out:
            out.append(effort)
    return out


def _retry_effort(config: dict[str, Any]) -> str:
    """1.1.0's single retry effort: the first of :func:`_retry_efforts`."""
    return _retry_efforts(config)[0]


def _request_input(config: dict[str, Any], effort: str) -> dict[str, Any]:
    """The provider knobs, as ``analyze-text`` 1.2.3 sends them, at ``effort``."""
    out: dict[str, Any] = {}
    max_tokens = _max_tokens(config)
    if max_tokens is not None:
        out["maxTokens"] = max_tokens
    if effort not in (None, "", "none"):
        out["reasoning"] = {"effort": str(effort)}
    return out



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
        raise NodePermanentError("prompt must reference a prompt by promptId")
    alias = DEFAULT_ALIAS
    if isinstance(prompt, dict):
        # The binding: an exact version, a label, or a major range; never a moving alias.
        for key in ("version", "label", "range"):
            value = prompt.get(key)
            if isinstance(value, str) and value.strip():
                alias = value.strip()
                break
    return str(prompt_id), alias


def _variables(config: dict[str, Any]) -> dict[str, Any]:
    """The variables as the middleware resolved them; an unresolved reference fails here."""
    raw = config.get("variables")
    variables = dict(raw) if isinstance(raw, dict) else {}
    for name, value in variables.items():
        if isinstance(value, str) and "{{" in value:
            raise NodePermanentError(
                f"variable {name!r} still holds an unresolved reference {value[:80]!r}"
            )
    return variables


# ---------------------------------------------------------------------------- model


def _diagnostics(result: dict[str, Any]) -> dict[str, Any]:
    diagnostics = result.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return {}
    keep = (
        "promptVersion",
        "enforcementMode",
        "enforcementRequested",
        "enforcementDegraded",
        "redactedSlots",
        "schemaViolations",
    )
    return {k: diagnostics[k] for k in keep if k in diagnostics}


def _answer_text(result: dict[str, Any]) -> str:
    messages = (result.get("output") or {}).get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    return content if isinstance(content, str) else str(content)


def _wait_for_job(ctx: NodeContext, job_id: str, deadline: float) -> dict[str, Any]:
    """Poll a queued job until it is terminal; its result body."""
    status = "queued"
    while True:
        job = ctx.models.get_job(job_id)
        status = str(job.get("status") or status).strip().lower()
        if status in _TERMINAL_OK:
            try:
                return read_job_result(ctx.http, job)
            except ModelsJobError as exc:
                raise NodePermanentError(f"guard-partition-output: {exc}") from exc
        if status in _TERMINAL_FAILED:
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            raise NodePermanentError(
                f"guard-partition-output: retried partition job {job_id} finished as "
                f"{status!r} ({error.get('code') or 'no code'}: "
                f"{error.get('message') or 'no message'})"
            )
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise NodePermanentError(
                f"guard-partition-output: retried partition job {job_id} did not finish "
                f"within the step's {RETRY_BUDGET_SECONDS:g} s retry budget "
                f"(last status {status!r})"
            )
        _sleep(min(POLL_SECONDS, remaining))


def _rerun(
    ctx: NodeContext, config: dict[str, Any], deadline: float, effort: str
) -> tuple[dict[str, Any], str | None]:
    """Submit the partition request again at ``effort``; ``(result body, job id)``."""
    body, job_id = _submit(ctx, config, effort)
    if job_id is None:
        return body, None
    return _wait_for_job(ctx, job_id, deadline), job_id


def _submit(
    ctx: NodeContext, config: dict[str, Any], effort: str
) -> tuple[dict[str, Any], str | None]:
    """Submit the partition request at ``effort``: ``(inline answer, None)`` or
    ``({}, job id)``."""
    prompt_id, alias = _prompt_ref(config)
    if not config.get("model"):
        raise NodePermanentError("model is required to retry the partition")
    submitted = ctx.models.invoke(
        model=config["model"],
        input=_request_input(config, effort),
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": _prompt_ref_body(prompt_id, alias),
            "variables": _variables(config),
        },
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
        async_=True,
    )
    job_id = str(submitted.get("jobId") or "").strip()
    if not job_id:
        if submitted.get("output"):
            # A model with no queued path answers inline.
            return submitted, None
        raise NodePermanentError(
            "guard-partition-output: the Models Service accepted the retry without a "
            f"jobId or an answer (keys: {sorted(submitted)})"
        )
    return {}, job_id


def _race(
    ctx: NodeContext,
    config: dict[str, Any],
    deadline: float,
    efforts: list[str],
    judge: Any,
    log: Any,
    rejected: Any = None,
) -> tuple[dict[str, Any] | None, str | None, str, list[str]]:
    """1.2.0: one retry round at every effort at once; the first usable answer.

    ``(result body, job id, effort, [])``, or ``(None, None, efforts, reasons)`` when
    every job of the round answered degenerate, failed or (1.3.0) did not finish within
    :data:`ROUND_BUDGET_SECONDS`. ``judge(body)`` lists an answer's degenerate reasons;
    ``rejected(body, job_id, effort, reasons)`` (1.3.0) sees every answer turned down.
    """
    reasons: list[str] = []

    def turn_down(body: dict[str, Any], job_id: str | None, effort: str) -> bool:
        found = judge(body)
        if not found:
            return False
        reasons.extend(r for r in found if r not in reasons)
        if rejected is not None:
            rejected(body, job_id, effort, found)
        return True

    jobs: list[tuple[str, str]] = []
    for effort in efforts:
        body, job_id = _submit(ctx, config, effort)
        if job_id is None:
            if not turn_down(body, None, effort):
                return body, None, effort, []
            continue
        jobs.append((job_id, effort))
    round_deadline = min(deadline, _monotonic() + ROUND_BUDGET_SECONDS)
    while jobs:
        for job_id, effort in list(jobs):
            job = ctx.models.get_job(job_id)
            status = str(job.get("status") or "queued").strip().lower()
            if status in _TERMINAL_OK:
                try:
                    body = read_job_result(ctx.http, job)
                except ModelsJobError as exc:
                    raise NodePermanentError(f"guard-partition-output: {exc}") from exc
                jobs.remove((job_id, effort))
                if not turn_down(body, job_id, effort):
                    return body, job_id, effort, []
                log.warning(
                    "guard-partition-output: a raced retry answered degenerate",
                    extra={"job_id": job_id, "reasoning_effort": effort},
                )
            elif status in _TERMINAL_FAILED:
                jobs.remove((job_id, effort))
                if "job_failed" not in reasons:
                    reasons.append("job_failed")
                log.warning(
                    "guard-partition-output: a raced retry job failed",
                    extra={"job_id": job_id, "reasoning_effort": effort, "status": status},
                )
        if not jobs:
            break
        remaining = round_deadline - _monotonic()
        if remaining <= 0:
            if _monotonic() >= deadline:
                raise NodePermanentError(
                    f"guard-partition-output: no raced retry job finished within the step's "
                    f"{RETRY_BUDGET_SECONDS:g} s retry budget"
                )
            log.warning(
                "guard-partition-output: a raced retry round did not finish in time",
                extra={"job_ids": [j for j, _e in jobs], "budget_seconds": ROUND_BUDGET_SECONDS},
            )
            reasons.append("job_timeout")
            break
        _sleep(min(POLL_SECONDS, remaining))
    return None, None, "+".join(efforts), reasons


def _submitted_job(data: dict[str, Any]) -> dict[str, Any] | None:
    """1.3.0: the partition step's job handle, when this step reads the job itself.

    ``analyze-text``'s submit output (``event_source``, ``job_id`` and ``metadata`` at the
    top), or a resumed wait's ``job_handle``. An answer (``analysis``) is never a handle.
    """
    if "analysis" in data:
        return None
    for handle in (data, data.get("job_handle")):
        if (
            isinstance(handle, dict)
            and str(handle.get("event_source") or "") == MODELS_EVENT_SOURCE
            and str(handle.get("job_id") or "").strip()
        ):
            return handle
    return None


def _first_job(
    ctx: NodeContext, handle: dict[str, Any], log: Any
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """Poll the partition step's job: ``(result body, job, reason)``; the body is
    ``None`` when the job failed (``job_failed``) or did not finish within
    :data:`FIRST_JOB_BUDGET_SECONDS` (``job_timeout``), and it is then retried like a
    degenerate answer."""
    if ctx.models is None:
        raise RuntimeError("guard-partition-output: ctx.models is required to read the job")
    job_id = str(handle["job_id"]).strip()
    deadline = _monotonic() + FIRST_JOB_BUDGET_SECONDS
    status = "queued"
    while True:
        job = ctx.models.get_job(job_id)
        status = str(job.get("status") or status).strip().lower()
        if status in _TERMINAL_OK:
            try:
                return read_job_result(ctx.http, job), job, ""
            except ModelsJobError as exc:
                raise NodePermanentError(f"guard-partition-output: {exc}") from exc
        if status in _TERMINAL_FAILED:
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            log.warning(
                "guard-partition-output: the partition job failed",
                extra={
                    "job_id": job_id,
                    "status": status,
                    "error_code": error.get("code"),
                    "error_message": str(error.get("message") or "")[:300],
                },
            )
            return None, job, "job_failed"
        remaining = deadline - _monotonic()
        if remaining <= 0:
            log.warning(
                "guard-partition-output: the partition job did not finish in time",
                extra={
                    "job_id": job_id,
                    "status": status,
                    "budget_seconds": FIRST_JOB_BUDGET_SECONDS,
                },
            )
            return None, job, "job_timeout"
        _sleep(min(FIRST_POLL_SECONDS, remaining))


# ---------------------------------------------------------------------------- handler


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Pass a usable partition through; retry a placeholder; fail when retries run out."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    retry = _bool(config.get("retryOnDegenerate"), "retryOnDegenerate", True)
    max_retries = int(
        _number(config.get("maxRetries"), "maxRetries", DEFAULT_MAX_RETRIES, 0, MAX_RETRIES)
    )
    min_coverage = _number(
        config.get("minCoverageFraction"), "minCoverageFraction", DEFAULT_MIN_COVERAGE, 0, 1
    )
    accept_low = _bool(
        config.get("acceptLowCoverageLastResort"), "acceptLowCoverageLastResort", True
    )
    cues = config.get("cues")
    if isinstance(cues, str) and "{{" in cues:
        raise NodePermanentError(f"cues still holds an unresolved reference {cues[:80]!r}")
    first_effort = _first_effort(config)
    retry_efforts = _retry_efforts(config)
    retry_effort = retry_efforts[0]
    prompt_id = str(data.get("prompt_id") or "")

    analysis = data.get("analysis")
    output: dict[str, Any] = {
        "analysis": analysis if isinstance(analysis, (str, dict)) else "",
        "provider": data.get("provider"),
        "usage": data.get("usage"),
        "prompt_id": prompt_id or None,
        "prompt_diagnostics": data.get("prompt_diagnostics") or {},
        "async": bool(data.get("async", False)),
        "job_id": data.get("job_id"),
    }
    history: list[dict[str, Any]] = []
    # The retry whose answer is kept, and its prompt ref. Only that call is recorded as
    # this step's model invocation: recording every retry credited the placeholder
    # answers too, so the written entities named two or three partition calls instead
    # of the one whose partition they came from. With no retry nothing is recorded and
    # the upstream partition call's contribution passes through.
    accepted: tuple[dict[str, Any], str, str] | None = None
    # 1.3.0: the best answer whose only fault is low coverage, kept as the last resort.
    best: dict[str, Any] | None = None

    def consider(answer: dict[str, Any], kept: Any, effort: str) -> None:
        nonlocal best
        fraction = coverage_fraction(answer["analysis"], cues)
        if best is None or fraction > best["coverage"]:
            best = {"coverage": fraction, "output": dict(answer), "accepted": kept,
                    "effort": effort}  # fmt: skip

    def as_output(body: dict[str, Any], job_id: str | None, run_prompt_id: str) -> dict[str, Any]:
        return {
            "analysis": _answer_text(body),
            "provider": body.get("provider"),
            "usage": body.get("usage"),
            "prompt_id": run_prompt_id,
            "prompt_diagnostics": _diagnostics(body),
            "async": job_id is not None,
            "job_id": job_id,
        }

    def raced_rejected(body: dict[str, Any], job_id: str | None, effort: str, found: list[str]):
        if found == ["low_coverage"]:
            run_prompt_id, alias = _prompt_ref(config)
            consider(as_output(body, job_id, run_prompt_id), (body, run_prompt_id, alias), effort)

    pending: list[str] = []
    started = _monotonic()
    handle = _submitted_job(data)
    if handle is not None:
        # 1.3.0: this step reads the partition step's job (there is no collect step), so
        # the job's answer is recorded here, as the collect step recorded it.
        metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
        prompt_id = str(metadata.get("prompt_id") or handle.get("prompt_id") or prompt_id)
        if not prompt_id:
            prompt_id, _ = _prompt_ref(config)
        alias = str(metadata.get("alias") or _prompt_ref(config)[1])
        body, _job, why = _first_job(ctx, handle, log)
        output = {**output, "prompt_id": prompt_id, "async": True, "job_id": handle["job_id"]}
        if body is None:
            pending = [why]
        else:
            accepted = (body, prompt_id, alias)
            output.update(
                {
                    "analysis": _answer_text(body),
                    "provider": body.get("provider"),
                    "usage": body.get("usage"),
                    "prompt_diagnostics": _diagnostics(body),
                }
            )
    efforts = [first_effort]
    attempt = 1
    deadline: float | None = None
    below_coverage = False
    while True:
        reasons = pending or degenerate_reasons(output["analysis"], cues, min_coverage)
        if not pending and reasons == ["low_coverage"]:
            consider(output, accepted, efforts[-1])
        pending = []
        if not reasons:
            break
        history.append({"attempt": attempt, "reasons": reasons})
        log.warning(
            "guard-partition-output: degenerate partition",
            extra={
                "attempt": attempt,
                "reasons": reasons,
                "job_id": output["job_id"],
                "reasoning_effort": efforts[-1],
            },
        )
        if not retry or attempt > max_retries:
            if accept_low and best is not None:
                # 1.3.0: every answer was a real partition that left too much of the
                # transcript uncovered (an ad break the model does not segment).
                # normalize-partition fills the holes, so the best one is kept rather
                # than failing the window run.
                output, accepted = best["output"], best["accepted"]
                below_coverage = True
                log.warning(
                    "guard-partition-output: partition accepted below the coverage minimum",
                    extra={
                        "attempts": attempt,
                        "coverage": round(best["coverage"], 3),
                        "min_coverage": min_coverage,
                        "job_id": output["job_id"],
                        "reasoning_effort": best["effort"],
                    },
                )
                break
            raise NodePermanentError(
                f"guard-partition-output: the transcript partition is degenerate "
                f"({', '.join(reasons)}) after {attempt} attempt(s)"
                + ("" if retry else "; retry is off")
            )
        if ctx.models is None:
            raise RuntimeError("guard-partition-output: ctx.models is required to retry")
        if deadline is None:
            deadline = min(_monotonic() + RETRY_BUDGET_SECONDS, started + STEP_BUDGET_SECONDS)
        if len(retry_efforts) > 1:
            # 1.2.0: every effort at once; the first usable answer wins.
            body, job_id, won, why_not = _race(
                ctx, config, deadline, retry_efforts,
                lambda b: degenerate_reasons(_answer_text(b), cues, min_coverage), log,
                raced_rejected,
            )  # fmt: skip
            attempt += 1
            efforts.append(won)
            if body is None:
                # The round's own reasons, never a stand-in "not_a_json_object".
                pending = why_not or ["job_failed"]
                output = {**output, "analysis": "", "job_id": None}
                continue
        else:
            body, job_id = _rerun(ctx, config, deadline, retry_effort)
            attempt += 1
            efforts.append(retry_effort)
        run_prompt_id, alias = _prompt_ref(config)
        accepted = (body, run_prompt_id, alias)
        output = as_output(body, job_id, run_prompt_id)

    if accepted is not None:
        body, run_prompt_id, alias = accepted
        ctx.record_model_invocation_from_result(body, prompt_id=run_prompt_id, prompt_alias=alias)
    output.update(
        {
            "attempts": attempt,
            "retried": attempt > 1,
            "degenerate_reasons": history,
            "attempt_efforts": efforts,
            "accepted_below_coverage": below_coverage,
        }
    )
    log.info(
        "guard-partition-output: partition accepted",
        extra={"attempts": attempt, "job_id": output["job_id"], "below_coverage": below_coverage},
    )
    return NodeOutput(data=output)
