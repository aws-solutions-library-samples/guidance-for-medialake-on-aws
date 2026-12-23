"""Summarize Interview Segments node handler (1.0.1).

Writes a prose description of every interview a whole-asset partition found, and one
sentence on each named participant, with one model call per interview.

**Why it exists.** The VoD interview chain (``news-interview-lower-third-routed-pipeline``)
minted each interview with the partition's ``boundary_reason`` as its description: one short
clause ("Turn to Columbia protests"), because the partition prompt keeps its prose short so
its one answer covers the whole programme. Its persons had no description at all. The live
chain fixed the same gap with ``summarize-live-interview``, but that node works
on a live hour's outbox actions and keeps a cache in pipeline state, which a whole-asset
pipeline has neither of. This node makes the same call on the same prompt
(``interview-summary-live-prompt``) and judges the answer by the same checks (``summary.py``
is that node's interview half), on the partition's items.

**Where it sits.** After ``merge-onscreen-names`` and before ``collect-entities``. Its input is
the partition (``{items: [...], ...}``); its output is the same document with, on every
interview item:

* ``description`` — the accepted summary, else the item's ``boundary_reason``;
* ``summary_status`` — ``summarized`` or ``skipped``, and ``summary_reason`` when skipped;
* on each participant, ``description`` — the accepted sentence about them, else their stated
  ``role`` and ``affiliation`` joined ("Paris bureau chief, Bloomberg"), else nothing.

``collect-entities`` maps the participant's ``description`` onto a new person and
``materialize-entity-graph`` maps the item's onto the interview. Every other key passes
through unchanged.

**The call.** Every interview's job is submitted first, then all are polled, so N interviews
cost one job's latency. A rejected answer is asked again at ``retryReasoningEffort`` up to
``maxRetries`` times inside ``budgetSeconds``. Only an accepted call is recorded as this
step's model invocation.

**Never fails the run on a summary.** No transcript for the interview
(``transcript_unavailable``), a job that fails or does not finish in the budget
(``model_error``), or an answer still rejected after the retries (``summary_rejected``) keeps
the short description and records ``summary_status: skipped`` with the reason. Only a bad
configuration fails the step.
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

import summary as s  # noqa: E402
from medialake_node_core.models_jobs import read_job_result  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

SUMMARIZED = "summarized"
SKIPPED = "skipped"
DEFAULT_ALIAS = "^1"
DEFAULT_MAX_TOKENS = 16000
DEFAULT_MAX_RETRIES = 1
MAX_RETRIES = 2
DEFAULT_MAX_TRANSCRIPT_CHARS = 120_000
DEFAULT_BUDGET_SECONDS = 600.0
#: The node's Lambda runs 900 s; the budget stays well inside it so an overrun is this
#: node's own skipped result, not a Lambda timeout.
MAX_BUDGET_SECONDS = 780.0
POLL_SECONDS = 5.0
_EFFORTS = ("none", "low", "medium", "high")

_TERMINAL_OK = frozenset({"completed", "succeeded"})
_TERMINAL_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})

#: Indirected so tests run on a fake clock.
_sleep = time.sleep
_monotonic = time.monotonic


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


def _effort(value: Any, name: str, default: str) -> str:
    effort = default if value in (None, "") else str(value).strip().lower()
    if effort not in _EFFORTS:
        raise NodePermanentError(f"{name} must be one of none, low, medium or high; got {value!r}")
    return effort


def _unresolved(value: Any, name: str) -> None:
    if isinstance(value, str) and "{{" in value:
        raise NodePermanentError(f"{name} still holds an unresolved reference {value[:80]!r}")



def _prompt_ref_body(prompt_id: str, binding: str) -> dict[str, str]:
    """The ``promptRef`` the Models service compiles: id plus exactly one of version, range, label."""
    if re.fullmatch(r"\d+\.\d+\.\d+", binding):
        return {"promptId": prompt_id, "version": binding}
    if re.fullmatch(r"\^\d+(\.\d+){0,2}", binding):
        return {"promptId": prompt_id, "range": binding}
    return {"promptId": prompt_id, "label": binding}


def _prompt_ref(config: dict[str, Any]) -> tuple[str, str]:
    prompt = config.get("prompt")
    if isinstance(prompt, str):
        try:
            prompt = json.loads(prompt)
        except ValueError:
            prompt = None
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


def _request_input(max_tokens: int, effort: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if max_tokens > 0:
        out["maxTokens"] = max_tokens
    if effort != "none":
        out["reasoning"] = {"effort": effort}
    return out


def _walk(source: Any, path: str) -> Any:
    """``a.b.0.c`` into nested dicts and lists; ``source`` itself for an empty path."""
    current = source
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


# ---------------------------------------------------------------------------- items


def _clean(value: Any) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def _is_interview(item: dict[str, Any], only_when: dict[str, Any] | None) -> bool:
    if not only_when:
        return True
    value = _walk(item, str(only_when.get("path") or ""))
    equals = only_when.get("equals")
    allowed = equals if isinstance(equals, list) else [equals]
    return value in allowed


def request_for(item: dict[str, Any]) -> dict[str, Any]:
    """One interview item as the request ``summary.py`` reads (the live request's shape)."""
    participants = [
        {
            "speakerId": _clean(p.get("speaker_id")),
            "name": _clean(p.get("name")) or None,
            "role": _clean(p.get("role")) or None,
            "affiliation": _clean(p.get("affiliation")) or None,
        }
        for p in item.get("participants") or []
        if isinstance(p, dict)
    ]
    organizations = list(
        dict.fromkeys(p["affiliation"] for p in participants if p.get("affiliation"))
    )
    locations = [
        _clean(loc.get("name"))
        for loc in item.get("locations") or []
        if isinstance(loc, dict) and _clean(loc.get("name"))
    ]
    return {
        "startMs": s.ms_of(item.get("start_time")),
        "endMs": s.ms_of(item.get("end_time")),
        "participants": participants,
        "organizations": organizations,
        "topics": [t for t in item.get("topics") or [] if isinstance(t, dict)],
        "locations": locations,
        "subject": _clean(item.get("subject")),
        "boundaryReason": _clean(item.get("boundary_reason")),
    }


def stated_description(participant: dict[str, Any]) -> str:
    """A participant's role and affiliation as stated on air or on the name card."""
    parts = [_clean(participant.get("role")), _clean(participant.get("affiliation"))]
    return ", ".join(dict.fromkeys(p for p in parts if p))


def apply(item: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The item with its description, summary status and participant descriptions."""
    out = dict(item)
    summarized = result.get("status") == SUMMARIZED and result.get("description")
    out["description"] = (
        result["description"] if summarized else _clean(item.get("boundary_reason")) or None
    )
    out["summary_status"] = SUMMARIZED if summarized else SKIPPED
    if summarized:
        out.pop("summary_reason", None)
    else:
        out["summary_reason"] = result.get("reason") or "model_error"
    sentences = result.get("participants") or {}
    participants = []
    for participant in item.get("participants") or []:
        if not isinstance(participant, dict):
            participants.append(participant)
            continue
        copy = dict(participant)
        sentence = sentences.get(_clean(participant.get("speaker_id"))) if summarized else None
        description = sentence or stated_description(participant)
        if description:
            copy["description"] = description
        participants.append(copy)
    if "participants" in item:
        out["participants"] = participants
    return out


def _skipped(reason: str) -> dict[str, Any]:
    return {"status": SKIPPED, "reason": reason, "description": None, "participants": {}}


# ---------------------------------------------------------------------------- model


def _answer_text(body: dict[str, Any]) -> str:
    messages = (body.get("output") or {}).get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    if isinstance(content, list):  # content blocks: the text ones, in order
        return "".join(str(block.get("text") or "") for block in content if isinstance(block, dict))
    return content if isinstance(content, str) else json.dumps(content)


class _Job:
    """One interview's summary: its request, attempts and outcome."""

    def __init__(self, index: int, request: dict[str, Any], slots: dict[str, str]) -> None:
        self.index = index
        self.request = request
        self.slots = slots
        self.job_id: str | None = None
        self.body: dict[str, Any] | None = None
        self.attempts = 0
        self.result: dict[str, Any] | None = None
        self.error: str | None = None


class _Run:
    def __init__(self, ctx: NodeContext, config: dict[str, Any], log: Any) -> None:
        self.ctx = ctx
        self.log = log
        self.prompt_id, self.alias = _prompt_ref(config)
        self.model = config.get("model")
        if isinstance(self.model, str):
            _unresolved(self.model, "model")
        if not self.model:
            raise NodePermanentError("model is required to summarize an interview")
        self.max_tokens = int(
            _number(config.get("maxTokens"), "maxTokens", DEFAULT_MAX_TOKENS, 0, 1_000_000)
        )
        self.effort = _effort(config.get("reasoningEffort"), "reasoningEffort", "medium")
        self.retry_effort = _effort(
            config.get("retryReasoningEffort"), "retryReasoningEffort", "high"
        )
        self.max_retries = int(
            _number(config.get("maxRetries"), "maxRetries", DEFAULT_MAX_RETRIES, 0, MAX_RETRIES)
        )
        budget = _number(
            config.get("budgetSeconds"),
            "budgetSeconds",
            DEFAULT_BUDGET_SECONDS,
            10,
            MAX_BUDGET_SECONDS,
        )
        self.deadline = _monotonic() + budget

    def submit(self, job: _Job, effort: str) -> None:
        job.attempts += 1
        job.job_id, job.body, job.error = None, None, None
        try:
            submitted = self.ctx.models.invoke(
                model=self.model,
                input=_request_input(self.max_tokens, effort),
                mode="chat",
                prompt={
                    "type": "prompt_service",
                    "promptRef": _prompt_ref_body(self.prompt_id, self.alias),
                    "variables": job.slots,
                },
                metadata={
                    "nodeId": self.ctx.node_id,
                    "instanceId": self.ctx.instance_id,
                    "pipelineId": self.ctx.pipeline_id,
                    "executionId": self.ctx.execution_id,
                },
                async_=True,
            )
        except Exception as exc:  # a summary never fails the run: the interview is skipped
            job.error = f"submit failed: {type(exc).__name__}: {exc}"
            return
        job_id = str((submitted or {}).get("jobId") or "").strip()
        if job_id:
            job.job_id = job_id
        elif (submitted or {}).get("output"):
            job.body = submitted  # a model with no queued path answers inline
        else:
            job.error = "the Models Service returned neither a jobId nor an answer"

    def wait(self, jobs: list[_Job]) -> None:
        pending = [j for j in jobs if j.job_id and j.body is None and j.error is None]
        while pending:
            still: list[_Job] = []
            for job in pending:
                try:
                    record = self.ctx.models.get_job(job.job_id)
                    status = str(record.get("status") or "").strip().lower()
                    if status in _TERMINAL_OK:
                        job.body = read_job_result(self.ctx.http, record)
                        continue
                    if status in _TERMINAL_FAILED:
                        job.error = f"job {job.job_id} finished as {status!r}"
                        continue
                except Exception as exc:  # a summary never fails the run
                    job.error = f"poll failed: {type(exc).__name__}: {exc}"
                    continue
                still.append(job)
            pending = still
            if not pending:
                return
            remaining = self.deadline - _monotonic()
            if remaining <= 0:
                for job in pending:
                    job.error = f"job {job.job_id} did not finish within the step's budget"
                return
            _sleep(min(POLL_SECONDS, remaining))

    def judge(self, job: _Job, *, last_attempt: bool = False) -> list[str]:
        body = job.body or {}
        answer = s.parse_answer(_answer_text(body))
        reasons = s.rejection_reasons(answer, job.request)
        if reasons and last_attempt:
            # 1.0.1: one sentence too many is the model's commonest miss, and the cut
            # answer is still the summary; the boundary label would be worse.
            trimmed = s.trimmed_answer(answer, job.request)
            if trimmed is not None:
                self.log.info(
                    "summarize-interview-segments: summary cut to the sentence limit",
                    extra={"item": job.index, "attempt": job.attempts},
                )
                answer, reasons = trimmed, []
        if reasons:
            self.log.warning(
                "summarize-interview-segments: summary rejected",
                extra={"item": job.index, "attempt": job.attempts, "reasons": reasons},
            )
            return reasons
        self.ctx.record_model_invocation_from_result(
            body, prompt_id=self.prompt_id, prompt_alias=self.alias
        )
        job.result = {
            "status": SUMMARIZED,
            "reason": None,
            "description": answer["description"].strip(),
            "participants": s.participant_summaries(answer, job.request),
        }
        return []

    def run(self, jobs: list[_Job]) -> None:
        effort = self.effort
        batch = jobs
        while batch:
            for job in batch:
                self.submit(job, effort)
            self.wait(batch)
            retry: list[_Job] = []
            for job in batch:
                if job.error is not None:
                    self.log.warning(
                        "summarize-interview-segments: summary call failed",
                        extra={"item": job.index, "error": job.error},
                    )
                    job.result = _skipped("model_error")
                    continue
                last = job.attempts > self.max_retries or _monotonic() >= self.deadline
                if not self.judge(job, last_attempt=last):
                    continue
                if last:
                    job.result = _skipped("summary_rejected")
                else:
                    retry.append(job)
            batch, effort = retry, self.retry_effort


# ---------------------------------------------------------------------------- handler


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Describe every interview item and its participants; pass the document on."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    enabled = _bool(config.get("enabled"), "enabled", True)
    max_chars = int(
        _number(
            config.get("maxTranscriptChars"),
            "maxTranscriptChars",
            DEFAULT_MAX_TRANSCRIPT_CHARS,
            1000,
            1_000_000,
        )
    )
    transcript = config.get("transcript")
    _unresolved(transcript, "transcript")
    list_path = str(config.get("listPath") or "items").strip()
    if not list_path or "." in list_path:
        raise NodePermanentError("listPath must name a top-level key of the input, e.g. items")
    only_when = config.get("onlyWhen")
    if isinstance(only_when, str):
        try:
            only_when = json.loads(only_when) if only_when.strip() else None
        except ValueError:
            raise NodePermanentError("onlyWhen must be a JSON object") from None
    if only_when is not None and not isinstance(only_when, dict):
        raise NodePermanentError("onlyWhen must be an object {path, equals}")

    items = _walk(data, list_path)
    if not isinstance(items, list):
        raise NodePermanentError(f"no list of items at {list_path!r} in the input")

    targets = [
        (index, item)
        for index, item in enumerate(items)
        if isinstance(item, dict) and _is_interview(item, only_when)
    ]
    results: dict[int, dict[str, Any]] = {}
    jobs: list[_Job] = []
    if not enabled:
        results = {index: _skipped("disabled") for index, _ in targets}
    else:
        for index, item in targets:
            request = request_for(item)
            cues = s.cues_for(request, transcript, max_chars)
            if not cues:
                results[index] = _skipped("transcript_unavailable")
                continue
            jobs.append(_Job(index, request, s.slots_for(request, cues)))
        if jobs:
            if ctx.models is None:
                raise RuntimeError("summarize-interview-segments: ctx.models is required")
            _Run(ctx, config, log).run(jobs)
            for job in jobs:
                results[job.index] = job.result or _skipped("model_error")

    out_items = list(items)
    counts = {"requested": len(targets), "summarized": 0, "skipped": 0}
    for index, result in results.items():
        out_items[index] = apply(items[index], result)
        counts["summarized" if result.get("status") == SUMMARIZED else "skipped"] += 1
    log.info("INTERVIEW_SEGMENT_SUMMARIES", extra=counts)

    out = dict(data)
    out[list_path] = out_items
    out["summaries"] = counts
    return NodeOutput(data=out)
