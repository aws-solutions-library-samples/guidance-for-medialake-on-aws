"""Summarize Live Interview node handler (1.3.0).

**New in 1.3.0.** An answer refused only for one sentence too many (or the length that
comes with it) is cut to the sentence limit and accepted, instead of asked again and then
skipped: on a test deployment two interviews kept "No summary was written" after two answers of five
sentences. Story summaries get the same trim. With ``interview-summary-titled-live-prompt``
the answer also carries a ``title`` written from the whole interview; a usable one
(:func:`summary.title_of`) rides on the result, names the interview's upsert, and
``materialize-entity-graph`` 1.16.0 renames a minted interview to it. The partition's
subject saw only the tail a run read, so a long interview was named after its last part.
An answer without a title is judged as before.

**New in 1.2.0.** Every interview job and every story job that does not need this
batch's interview descriptions is submitted at once and polled together (1.1.1 made all
stories wait for the interviews); a story with a part that is one of this batch's
interviews still waits for its description. ``cues_for`` reads the action's own ``cues``
(reconcile-live-partition 1.7.0 embeds them, because the summary now runs one run after
the decision). An accepted answer has each participant's ``variants`` replaced by the
request's canonical ``name``. ``actions`` may be a list of candidate lists; the first
that is a list is used (the template passes ``[ack's, decide's]``).

Writes the description of each live interview that became final in this run, with one
model call per interview (pipeline-state-live-entities, option 2).

**Why it exists.** A live interview's description was the partition's
``boundary_reason``: one short clause, because the partition prompt keeps its prose short
so the answer covers the whole tail. Users saw a few words. The summary is a separate call
on the finished interview's own transcript, made once, when the interview becomes final
(settle, finalize), never during the tail partition.

**Where it sits.** Between ``n_voice_store`` and ``n_materialize`` in
``live-hour-interviews-incremental``. ``reconcile-live-partition`` emits one
``summarize_interview`` outbox action per interview that became final; this node fills
it and the same-seq ``upsert_interview``/``close_interview`` with the description, so the
interview is minted or closed with the full text, and ``materialize-entity-graph`` applies
the result (the interview's block and each person's description). The manifest's
``lineage.outputPolicy`` is ``append``, so the mint in the same run carries the summary
prompt and model in ``producedBy`` alongside the partition's.

**The call.** Every uncached interview's job is submitted first, then all are polled
(``async_=True``, the ``guard-partition-output`` 1.1.0 pattern), so N interviews cost
one job's latency, not N. An answer the node rejects (``summary.rejection_reasons``) is
asked again at ``retryReasoningEffort``, up to ``maxRetries`` times, inside
``budgetSeconds``. Only the accepted call is recorded as this step's model invocation.

**Never fails the run on a summary.** No transcript for the interview
(``transcript_unavailable``), a job that fails or does not finish in the budget
(``model_error``), or an answer still rejected after the retries (``summary_rejected``)
gives a ``skipped`` result: the interview keeps its short line and records
``summaryStatus: skipped`` with the reason. Only a bad configuration fails the step.

**Replay.** Accepted results are cached in the pipeline-state slot ``summaries`` (one
document per hour group, keyed by mint key), so a replayed action reuses the summary
instead of paying for a second call.

**1.1.0: stories** (live). After every ``summarize_interview`` in the
batch, each ``summarize_story`` action (``reconcile-live-partition`` 1.5.0, one per story
that gained a part or went final) gets one call to ``storyPrompt``
(``story-summary-live-prompt`` 1.0.0, no prompt caching): the newest 40 parts in full and
the earlier ones as ``{kind, startAt, name}``, an empty part summary filled from this
batch's interview descriptions. The same submit-then-poll, retry and budget apply; an
answer is refused for the reasons in ``summary.story_rejection_reasons``. The result rides
on the action for ``materialize-entity-graph`` 1.8.0, is cached by
``{storyMintKey}:{part count}:{final}`` in the ``summaries`` slot of the story's SOURCE
group (the stories outbox is per source, so another hour's run or the stories-only run
reuses it instead of paying for a second call; 1.1.1 prunes that cache on every write: a
story keeps only its newest entry and a final story's entry goes after
``summary.STORY_CACHE_FINAL_KEEP_SECONDS``), and is written back to the source's ``stories``
document: the story's summary and status, and each part's summary from this
batch's interview results. A write-back that loses every conflict retry is skipped and
logged (``LiveStorySummaryWriteBackSkipped``), never fatal. Then an accepted summary is
searched against the other stories (``GET /entities/search/semantic``); each candidate
that passes the checks of ``summary.judge_candidate`` becomes a ``possibly-same-story``
``set_links`` action (``p-`` id, at most three) appended to ``pending_actions``. A search
that fails logs ``LiveStoryMatchUnavailable`` and proposes nothing.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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

import summary as s  # noqa: E402
from medialake_node_core.models_jobs import read_job_result  # noqa: E402
from medialake_node_core.provenance import contribution_from_result  # noqa: E402
from medialake_node_core.state import (  # noqa: E402
    NO_CHANGE,
    StateConflictExhausted,
    StateTooLarge,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

CACHE_SLOT = "summaries"
#: 1.1.0: the source's stories document (reconcile-live-partition 1.5.0), group = source.
STORIES_SLOT = "stories"
DEFAULT_MATCH_MIN_SCORE = 0.90
MATCH_K = 10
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
#: 1.1.1: wall-clock epoch seconds, for the story cache's ``cachedAt`` and its pruning.
_wall = time.time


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


def _actions(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
    """The outbox actions: the ``actions`` setting, else the input's ``pending_actions``."""
    raw = config.get("actions")
    if raw in (None, ""):
        raw = data.get("pending_actions")
    if isinstance(raw, list) and raw and all(c is None or isinstance(c, list) for c in raw):
        # 1.2.0: candidate lists, the first that is a list wins ([ack's, decide's]).
        raw = next((c for c in raw if isinstance(c, list)), [])
    _unresolved(raw, "actions")
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise NodePermanentError("actions must be a JSON array of outbox actions") from None
    if not isinstance(raw, list):
        raise NodePermanentError(
            f"actions must be a list of outbox actions; got {type(raw).__name__}"
        )
    return [a for a in raw if isinstance(a, dict)]



def _prompt_ref_body(prompt_id: str, binding: str) -> dict[str, str]:
    """The ``promptRef`` the Models service compiles: id plus exactly one of version, range, label."""
    if re.fullmatch(r"\d+\.\d+\.\d+", binding):
        return {"promptId": prompt_id, "version": binding}
    if re.fullmatch(r"\^\d+(\.\d+){0,2}", binding):
        return {"promptId": prompt_id, "range": binding}
    return {"promptId": prompt_id, "label": binding}


def _prompt_ref(config: dict[str, Any], name: str = "prompt") -> tuple[str, str]:
    prompt = config.get(name)
    if isinstance(prompt, str):
        try:
            prompt = json.loads(prompt)
        except ValueError:
            prompt = None
    prompt_id = prompt.get("promptId") if isinstance(prompt, dict) else None
    if not prompt_id or "{{" in str(prompt_id):
        raise NodePermanentError(f"{name} must reference a prompt by promptId")
    alias = DEFAULT_ALIAS
    if isinstance(prompt, dict):
        # The binding: an exact version, a label, or a major range; never a moving alias.
        for key in ("version", "label", "range"):
            value = prompt.get(key)
            if isinstance(value, str) and value.strip():
                alias = value.strip()
                break
    return str(prompt_id), alias


def _deadline(config: dict[str, Any]) -> float:
    """The monotonic time every summary job of the step (interviews and stories) ends by."""
    budget = _number(
        config.get("budgetSeconds"),
        "budgetSeconds",
        DEFAULT_BUDGET_SECONDS,
        10,
        MAX_BUDGET_SECONDS,
    )
    return _monotonic() + budget


def _request_input(max_tokens: int, effort: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if max_tokens > 0:
        out["maxTokens"] = max_tokens
    if effort != "none":
        out["reasoning"] = {"effort": effort}
    return out


# ---------------------------------------------------------------------------- model


def _answer_text(body: dict[str, Any]) -> str:
    messages = (body.get("output") or {}).get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    if isinstance(content, list):  # content blocks: the text ones, in order
        return "".join(str(block.get("text") or "") for block in content if isinstance(block, dict))
    return content if isinstance(content, str) else json.dumps(content)


#: The token counts the Models Service reports in ``usage``. interview-summary-live-prompt
#: 1.0.1 caches nothing, so an attempt's input arrives as ``inputTokens``; the cache counts
#: stay for a tenant prompt that turns caching back on (1.0.0 wrote every call's input
#: to the cache, and no call read it back).
USAGE_KEYS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")


def _add_usage(total: dict[str, Any], body: dict[str, Any]) -> None:
    """Add one attempt's reported token counts and priced cost (``cost.totalCost``) to ``total``."""
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    for key in USAGE_KEYS:
        total[key] = int(total.get(key) or 0) + int(usage.get(key) or 0)
    cost = body.get("cost") if isinstance(body.get("cost"), dict) else {}
    amount = cost.get("totalCost")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        total["costUsd"] = round(float(total.get("costUsd") or 0.0) + float(amount), 8)


class _Job:
    """One interview's (or 1.1.0, one story's) summary: its request, attempts and outcome."""

    def __init__(
        self,
        action: dict[str, Any],
        slots: dict[str, str],
        started: float,
        *,
        parts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.action = action
        self.request = action.get("request") if isinstance(action.get("request"), dict) else {}
        self.mint = str((action.get("entityRef") or {}).get("mintKey") or "")
        #: A story job's parts as the prompt reads them; ``None`` for an interview.
        self.parts = parts
        self.slots = slots
        self.started = started
        self.job_id: str | None = None
        self.body: dict[str, Any] | None = None
        self.attempts = 0
        self.efforts: list[str] = []
        self.rejections: list[list[str]] = []
        self.usage: dict[str, Any] = dict.fromkeys(USAGE_KEYS, 0)
        self.result: dict[str, Any] | None = None
        self.error: str | None = None


class _Run:
    def __init__(
        self,
        ctx: NodeContext,
        config: dict[str, Any],
        log: Any,
        *,
        prompt_ref: tuple[str, str] | None = None,
        deadline: float | None = None,
    ) -> None:
        self.ctx = ctx
        self.log = log
        self.prompt_id, self.alias = prompt_ref or _prompt_ref(config)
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
        self.deadline = deadline if deadline is not None else _deadline(config)

    def submit(self, job: _Job, effort: str) -> None:
        """Queue one attempt; an inline answer is kept as the attempt's body."""
        job.attempts += 1
        job.efforts.append(effort)
        job.job_id, job.body = None, None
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
            self.log.warning(
                "summarize-live-interview: summary submit failed",
                extra={"mint_key": job.mint, "error": job.error},
                exc_info=True,
            )
            return
        job_id = str((submitted or {}).get("jobId") or "").strip()
        if job_id:
            job.job_id = job_id
        elif (submitted or {}).get("output"):
            job.body = submitted  # a model with no queued path answers inline
        else:
            job.error = "the Models Service returned neither a jobId nor an answer"

    def wait(self, jobs: list[_Job]) -> None:
        """Poll every queued job until it is terminal or the budget runs out."""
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
                        error = record.get("error") if isinstance(record.get("error"), dict) else {}
                        job.error = (
                            f"job {job.job_id} finished as {status!r} "
                            f"({error.get('code') or 'no code'}: {error.get('message') or 'no message'})"
                        )
                        continue
                except Exception as exc:  # a summary never fails the run
                    job.error = f"poll failed: {type(exc).__name__}: {exc}"
                    self.log.warning(
                        "summarize-live-interview: summary poll failed",
                        extra={"mint_key": job.mint, "job_id": job.job_id, "error": job.error},
                        exc_info=True,
                    )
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

    def judge(self, job: _Job) -> list[str]:
        """Check the attempt's answer; on acceptance, record the call and set the result."""
        body = job.body or {}
        _add_usage(job.usage, body)
        answer = s.parse_answer(_answer_text(body))
        if job.parts is not None:
            return self._judge_story(job, body, answer)
        reasons = s.rejection_reasons(answer, job.request)
        trimmed = s.trimmed_answer(answer, reasons, job.request)
        if trimmed is not None:
            # 1.3.0: only too long; the first four sentences are the summary.
            self.log.info(
                "summarize-live-interview: summary trimmed to the sentence limit",
                extra={"mint_key": job.mint, "attempt": job.attempts, "reasons": reasons},
            )
            answer, reasons = trimmed, []
        if reasons:
            job.rejections.append(reasons)
            self.log.warning(
                "summarize-live-interview: summary rejected",
                extra={"mint_key": job.mint, "attempt": job.attempts, "reasons": reasons},
            )
            return reasons
        self.ctx.record_model_invocation_from_result(
            body, prompt_id=self.prompt_id, prompt_alias=self.alias
        )
        job.result = {
            "status": s.SUMMARIZED,
            "reason": None,
            "description": answer["description"].strip(),
            # 1.3.0: the title from the whole interview, when the prompt wrote a usable one.
            "title": s.title_of(answer),
            "persons": s.persons_of(answer, job.request),
            "contribution": contribution_from_result(
                body, role="generation", prompt_id=self.prompt_id, prompt_alias=self.alias
            ),
            "attempts": job.attempts,
            "latencyMs": self._latency(job),
            "usage": dict(job.usage),
            "cached": False,
        }
        return []

    def _judge_story(self, job: _Job, body: dict[str, Any], answer: Any) -> list[str]:
        reasons = s.story_rejection_reasons(answer, job.action, job.parts or [])
        trimmed = s.trimmed_story_answer(answer, reasons, job.action, job.parts or [])
        if trimmed is not None:
            self.log.info(
                "summarize-live-interview: story summary trimmed to the sentence limit",
                extra={"story_mint_key": job.mint, "attempt": job.attempts, "reasons": reasons},
            )
            answer, reasons = trimmed, []
        if reasons:
            job.rejections.append(reasons)
            self.log.warning(
                "summarize-live-interview: story summary rejected",
                extra={"story_mint_key": job.mint, "attempt": job.attempts, "reasons": reasons},
            )
            return reasons
        self.ctx.record_model_invocation_from_result(
            body, prompt_id=self.prompt_id, prompt_alias=self.alias
        )
        job.result = {
            "status": s.SUMMARIZED,
            "reason": None,
            "summary": " ".join(str(answer["summary"]).split()),
            "contribution": contribution_from_result(
                body, role="generation", prompt_id=self.prompt_id, prompt_alias=self.alias
            ),
            "attempts": job.attempts,
            "latencyMs": self._latency(job),
            "usage": dict(job.usage),
            "cached": False,
        }
        return []

    def _latency(self, job: _Job) -> int:
        return int(round((_monotonic() - job.started) * 1000))

    def give_up(self, job: _Job, reason: str) -> None:
        make = s.story_skipped if job.parts is not None else s.skipped
        job.result = make(
            reason,
            attempts=job.attempts,
            latencyMs=self._latency(job),
            usage=dict(job.usage),
        )

    def run(self, jobs: list[_Job]) -> None:
        """Submit every job, poll them all, retry the rejected ones, until each has a result."""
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
                        "summarize-live-interview: summary call failed",
                        extra={"mint_key": job.mint, "error": job.error},
                    )
                    self.give_up(job, "model_error")
                    continue
                if not self.judge(job):
                    continue
                if job.attempts > self.max_retries or _monotonic() >= self.deadline:
                    self.give_up(job, "summary_rejected")
                else:
                    retry.append(job)
            batch, effort = retry, self.retry_effort


# ---------------------------------------------------------------------------- handler


def _cached(ctx: NodeContext, group: str | None = None) -> dict[str, Any]:
    """The ``summaries`` cache of the run's group, or of ``group`` (a story's source)."""
    if ctx.state is None:
        return {}
    scope = ctx.state.pipeline() if group is None else ctx.state.pipeline(group=group)
    document = scope.get(CACHE_SLOT)
    value = document.value if document is not None else None
    entries = (value or {}).get("entries") if isinstance(value, dict) else None
    return dict(entries) if isinstance(entries, dict) else {}


def _store(ctx: NodeContext, entries: dict[str, Any], log: Any, group: str | None = None) -> None:
    """Add ``entries`` to the ``summaries`` cache of the run's group, or of ``group``.

    1.1.1: a story source's group (``group`` set) is pruned on the same write
    (``summary.merge_story_cache``): a story keeps only its newest entry, and a final
    story's entry goes once it is older than the idle timeout. The run's own group holds
    interview entries keyed by the hour and is left as 1.1.0 kept it.
    """
    if not entries:
        return
    if ctx.state is None:
        log.warning("summarize-live-interview: no pipeline state; summaries are not cached")
        return
    if group is None:
        ctx.state.pipeline().update(
            CACHE_SLOT, lambda current: s.merge_cache(current, entries, NO_CHANGE)
        )
        return
    now = _wall()
    ctx.state.pipeline(group=group).update(
        CACHE_SLOT,
        lambda current: s.merge_story_cache(current, entries, NO_CHANGE, now_epoch=now),
    )


def _story_part_mints(action: dict[str, Any]) -> set[str]:
    """The interview mint keys a story action's parts name (``partMintKey``)."""
    return {
        str(p.get("partMintKey") or "")
        for p in action.get("parts") or []
        if isinstance(p, dict) and p.get("partMintKey")
    }


def _story_sources(stories: list[dict[str, Any]]) -> dict[str, str]:
    """``story cache key -> source asset id`` for the batch's story actions that name one."""
    out: dict[str, str] = {}
    for action in stories:
        source = str(action.get("sourceAssetId") or "").strip()
        if source:
            out[s.story_cache_key(action)] = source
    return out


def _story_cache(ctx: NodeContext, run_cache: dict[str, Any], sources: set[str]) -> dict[str, Any]:
    """The run's cache overlaid with each story source's own ``summaries`` cache.

    A story's outbox is per SOURCE, so every hour run of the source (and the stories-only
    run, whose group is the source) may carry the same ``summarize_story``. Keyed by the
    source, the summary one run paid for is the one the others reuse (review finding 4).
    """
    merged = dict(run_cache)
    for source in sorted(sources):
        merged.update(_cached(ctx, source))
    return merged


def _counts() -> dict[str, Any]:
    return {
        "requested": 0,
        "summarized": 0,
        "skipped": 0,
        "cached": 0,
        "retried": 0,
        "latency_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
        # 1.1.0: the story summaries and the cross-source proposals.
        "stories_requested": 0,
        "stories_summarized": 0,
        "stories_skipped": 0,
        "stories_cached": 0,
        "story_proposals": 0,
    }


def _add_counts(counts: dict[str, Any], result: dict[str, Any]) -> None:
    """Add one result's retries and token counts (a cached result has no usage)."""
    if int(result.get("attempts") or 0) > 1:
        counts["retried"] += 1
    usage = result.get("usage") if not result.get("cached") else None
    usage = usage if isinstance(usage, dict) else {}
    counts["input_tokens"] += int(usage.get("inputTokens") or 0)
    counts["output_tokens"] += int(usage.get("outputTokens") or 0)
    counts["cache_read_tokens"] += int(usage.get("cacheReadTokens") or 0)
    counts["cache_write_tokens"] += int(usage.get("cacheWriteTokens") or 0)
    counts["cost_usd"] = round(counts["cost_usd"] + float(usage.get("costUsd") or 0.0), 8)


def _usage_extra(result: dict[str, Any]) -> dict[str, Any]:
    usage = result.get("usage") if not result.get("cached") else None
    usage = usage if isinstance(usage, dict) else {}
    return {
        "status": result["status"],
        "reason": result.get("reason"),
        "attempts": int(result.get("attempts") or 0),
        "cached": bool(result.get("cached")),
        "latency_ms": int(result.get("latencyMs") or 0),
        "input_tokens": int(usage.get("inputTokens") or 0),
        "output_tokens": int(usage.get("outputTokens") or 0),
        "cache_read_tokens": int(usage.get("cacheReadTokens") or 0),
        "cache_write_tokens": int(usage.get("cacheWriteTokens") or 0),
        "cost_usd": float(usage.get("costUsd") or 0.0),
    }


def _emf(ctx: NodeContext, metrics: dict[str, int], **properties: Any) -> None:
    """One CloudWatch embedded-metric document on stdout (dimension ``NodeId``).

    EMF is read from the function's stdout, which is why this writes there directly
    instead of through the logger (the logger wraps every line in its own envelope).
    """
    if not metrics:
        return
    document = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Nodes"),
                    "Dimensions": [["NodeId"]],
                    "Metrics": [{"Name": name, "Unit": "Count"} for name in sorted(metrics)],
                }
            ],
        },
        "NodeId": ctx.node_id or "summarize-live-interview",
        "pipeline_id": ctx.pipeline_id,
        **properties,
        **metrics,
    }
    sys.stdout.write(json.dumps(document, default=str) + "\n")


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _interview_config(config: dict[str, Any]) -> tuple[bool, int, Any]:
    """``(enabled, maxTranscriptChars, transcript)``, checked whether or not the batch has
    an interview to summarize, so a bad configuration fails every run (as 1.0.1)."""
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
    return enabled, max_chars, transcript


def _summarize_interviews(
    ctx: NodeContext,
    config: dict[str, Any],
    targets: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    cache: dict[str, Any],
    counts: dict[str, Any],
    deadline: float,
    started: float,
    log: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str]]:
    """1.0.1's interview summaries. Returns ``(actions, fresh cache entries, descriptions)``.

    ``descriptions`` maps each summarized interview's mint key to its description
    (fresh or cached): the story summaries fill empty part summaries from it and the
    write-back keeps it on the story's part.
    """
    enabled, max_chars, transcript = _interview_config(config)
    counts["requested"] = len(targets)
    results: dict[str, dict[str, Any]] = {}
    jobs: list[_Job] = []

    if not enabled:
        for action in targets:
            results[str(action["id"])] = s.skipped("disabled")
    else:
        for action in targets:
            request = action.get("request") if isinstance(action.get("request"), dict) else {}
            mint = str((action.get("entityRef") or {}).get("mintKey") or "")
            hit = cache.get(mint) if mint else None
            if (
                isinstance(hit, dict)
                and hit.get("status") == s.SUMMARIZED
                and hit.get("description")
            ):
                results[str(action["id"])] = {**hit, "cached": True, "latencyMs": 0}
                continue
            cues = s.cues_for(request, transcript, max_chars, action)
            if not cues:
                results[str(action["id"])] = s.skipped("transcript_unavailable")
                continue
            jobs.append(_Job(action, s.slots_for(request, cues), started))
        if jobs:
            if ctx.models is None:
                raise RuntimeError("summarize-live-interview: ctx.models is required")
            _Run(ctx, config, log, deadline=deadline).run(jobs)
            for job in jobs:
                result = job.result or s.skipped("model_error")
                request = (
                    job.action.get("request") if isinstance(job.action.get("request"), dict) else {}
                )
                results[str(job.action["id"])] = s.canonical_result(result, request)

    by_id = {str(a["id"]): a for a in targets}
    fresh: dict[str, Any] = {}
    descriptions: dict[str, str] = {}
    for action_id, result in results.items():
        actions = s.apply_result(actions, action_id, result)
        action = by_id[action_id]
        mint = str((action.get("entityRef") or {}).get("mintKey") or "")
        if result["status"] == s.SUMMARIZED:
            counts["summarized"] += 1
            if mint and result.get("description"):
                descriptions[mint] = str(result["description"])
            if result.get("cached"):
                counts["cached"] += 1
            elif mint:
                fresh[mint] = {k: v for k, v in result.items() if k != "cached"}
        else:
            counts["skipped"] += 1
        _add_counts(counts, result)
        log.info("LIVE_INTERVIEW_SUMMARY", extra={"mint_key": mint, **_usage_extra(result)})
    return actions, fresh, descriptions


def _summarize_stories(
    ctx: NodeContext,
    config: dict[str, Any],
    targets: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    cache: dict[str, Any],
    descriptions: dict[str, str],
    counts: dict[str, Any],
    deadline: float,
    started: float,
    log: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    """The story summaries. Returns ``(actions, fresh cache entries, results)``.

    ``results`` is keyed by action id. Every story summary waits for the batch's
    interview summaries, so a part that became final in this run is summarized with its
    own description.
    """
    enabled = _bool(config.get("storySummaries"), "storySummaries", True)
    counts["stories_requested"] = len(targets)
    results: dict[str, dict[str, Any]] = {}
    jobs: list[_Job] = []
    if not enabled:
        for action in targets:
            results[str(action["id"])] = s.story_skipped("disabled")
    else:
        prompt = _prompt_ref(config, "storyPrompt")
        for action in targets:
            hit = cache.get(s.story_cache_key(action))
            if isinstance(hit, dict) and hit.get("status") == s.SUMMARIZED and hit.get("summary"):
                # ``cachedAt`` (1.1.1) is the cache's own bookkeeping, not a result field.
                kept = {k: v for k, v in hit.items() if k != "cachedAt"}
                results[str(action["id"])] = {**kept, "cached": True, "latencyMs": 0}
                continue
            parts = s.story_parts(action, descriptions)
            if not parts:
                results[str(action["id"])] = s.story_skipped("no_parts")
                continue
            jobs.append(_Job(action, s.story_slots(action, parts), started, parts=parts))
        if jobs:
            if ctx.models is None:
                raise RuntimeError("summarize-live-interview: ctx.models is required")
            for job in jobs:
                job.mint = str(job.action.get("storyMintKey") or job.mint)
            _Run(ctx, config, log, prompt_ref=prompt, deadline=deadline).run(jobs)
            for job in jobs:
                results[str(job.action["id"])] = job.result or s.story_skipped("model_error")

    by_id = {str(a["id"]): a for a in targets}
    fresh: dict[str, Any] = {}
    for action_id, result in results.items():
        actions = s.apply_story_result(actions, action_id, result)
        action = by_id[action_id]
        if result["status"] == s.SUMMARIZED:
            counts["stories_summarized"] += 1
            if result.get("cached"):
                counts["stories_cached"] += 1
            else:
                fresh[s.story_cache_key(action)] = {
                    k: v for k, v in result.items() if k != "cached"
                }
        else:
            counts["stories_skipped"] += 1
        _add_counts(counts, result)
        log.info(
            "LIVE_STORY_SUMMARY",
            extra={
                "story_mint_key": str(action.get("storyMintKey") or ""),
                "story_key": action.get("storyKey"),
                "part_count": len(action.get("parts") or []),
                "final": action.get("final") is True,
                **_usage_extra(result),
            },
        )
    return actions, fresh, results


def _write_back(
    ctx: NodeContext,
    targets: list[dict[str, Any]],
    results: dict[str, dict[str, Any]],
    descriptions: dict[str, str],
    log: Any,
) -> None:
    """Each source's stories document gets this batch's summaries.

    Best effort: the next run's metadata block carries what was written, and a write-back
    that cannot land (every conflict retry lost, or the document at its size limit) is
    logged and counted, never fatal (resolved finding 13).
    """
    by_source: dict[str, dict[str, dict[str, Any]]] = {}
    for action in targets:
        result = results.get(str(action["id"]))
        source = str(action.get("sourceAssetId") or "").strip()
        mint = str(action.get("storyMintKey") or "").strip()
        if result is None or not source or not mint:
            continue
        by_source.setdefault(source, {})[mint] = {
            "status": result.get("status"),
            "reason": result.get("reason"),
            "summary": result.get("summary"),
            "partCount": len(action.get("parts") or []),
        }
    if not by_source:
        return
    if ctx.state is None:
        log.warning("summarize-live-interview: no pipeline state; story summaries are not kept")
        return
    for source, stories in by_source.items():
        try:
            ctx.state.pipeline(group=source).update(
                STORIES_SLOT,
                lambda current, stories=stories: s.write_back(
                    current, stories, descriptions, NO_CHANGE
                ),
            )
        except (StateConflictExhausted, StateTooLarge) as exc:
            log.warning(
                "LiveStorySummaryWriteBackSkipped",
                extra={
                    "source_asset_id": source,
                    "stories": sorted(stories),
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
            _emf(ctx, {"LiveStorySummaryWriteBackSkipped": 1}, source_asset_id=source)


def _entities_base_url() -> str:
    """Entity Service base URL, as materialize-entity-graph resolves it; empty when unset."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    return base.rstrip("/")


def _ok(response: Any) -> bool:
    return 200 <= int(getattr(response, "status_code", 0) or 0) < 300


def _items(response: Any) -> list[dict[str, Any]]:
    data = (response.json() or {}).get("data") or {}
    return [row for row in data.get("items") or [] if isinstance(row, dict)]


def _propose(
    ctx: NodeContext,
    action: dict[str, Any],
    summary: str,
    min_score: float,
    now: str,
    log: Any,
) -> list[dict[str, Any]]:
    """The ``possibly-same-story`` proposals of one summarized story.

    Best effort: a search that cannot be made or answers an error logs
    ``LiveStoryMatchUnavailable`` and proposes nothing; a candidate that cannot be read is
    passed over. The next summary of the story repeats the search.
    """
    mint = str(action.get("storyMintKey") or "")
    base = _entities_base_url()
    try:
        if not base or ctx.http is None:
            raise RuntimeError("no Entity Service URL or HTTP client")
        response = ctx.http.get(
            f"{base}/v1/entities/search/semantic",
            params={"q": summary, "k": str(MATCH_K), "entityType": "story"},
        )
        if not _ok(response):
            raise RuntimeError(f"semantic search answered {response.status_code}")
        hits = _items(response)
    except Exception as exc:  # a proposal never fails the run
        log.warning(
            "LiveStoryMatchUnavailable",
            extra={"story_mint_key": mint, "error": f"{type(exc).__name__}: {exc}"},
        )
        _emf(ctx, {"LiveStoryMatchUnavailable": 1}, story_mint_key=mint)
        return []

    own = s.entity_id_for_mint_key(str(ctx.tenant_id or ""), mint)
    story = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
    scored: list[tuple[float, str]] = []
    for hit in hits:
        candidate_id = str(hit.get("entityId") or "").strip()
        kind = str(hit.get("entityType") or "story")
        try:
            score = float(hit.get("score"))
        except (TypeError, ValueError):
            continue
        if not candidate_id or candidate_id == own or kind != "story" or score < min_score:
            continue
        scored.append((score, candidate_id))
    scored.sort(key=lambda item: (-item[0], item[1]))

    out: list[dict[str, Any]] = []
    for score, candidate_id in scored:
        if len(out) >= s.MATCH_MAX:
            break
        try:
            read = ctx.http.get(f"{base}/v1/entities/{candidate_id}", params={})
            if not _ok(read):
                continue
            candidate = (read.json() or {}).get("data") or {}
        except Exception as exc:  # a proposal never fails the run
            log.warning(
                "summarize-live-interview: story candidate read failed",
                extra={"story_mint_key": mint, "candidate": candidate_id, "error": str(exc)},
            )
            continue
        reason, shared = s.judge_candidate(story, candidate)
        if reason is None:
            continue
        out.append(
            s.proposal_action(
                action,
                candidate_id,
                s.story_block(candidate),
                reason=reason,
                score=score,
                shared=shared,
                now=now,
            )
        )
    if out:
        log.info(
            "LIVE_STORY_PROPOSALS",
            extra={"story_mint_key": mint, "proposals": [a["id"] for a in out]},
        )
    return out


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Fill every ``summarize_interview`` and ``summarize_story`` action; pass the actions on."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    actions = _actions(config, data)
    _interview_config(config)
    _bool(config.get("storySummaries"), "storySummaries", True)
    min_score = _number(
        config.get("storyMatchMinScore"),
        "storyMatchMinScore",
        DEFAULT_MATCH_MIN_SCORE,
        0,
        1,
    )

    interviews = [a for a in actions if a.get("kind") == s.SUMMARIZE and a.get("id")]
    stories = [a for a in actions if a.get("kind") == s.SUMMARIZE_STORY and a.get("id")]
    counts = _counts()
    if not interviews and not stories:
        return NodeOutput(data={"pending_actions": actions, "summaries": counts})
    started = _monotonic()
    deadline = _deadline(config)
    cache = _cached(ctx)

    fresh: dict[str, Any] = {}
    descriptions: dict[str, str] = {}
    # 1.2.0: a story waits for this batch's interviews only when one of its parts is one.
    batch_mints = {str((a.get("entityRef") or {}).get("mintKey") or "") for a in interviews} - {""}
    waiting = [a for a in stories if _story_part_mints(a) & batch_mints]
    at_once = [a for a in stories if a not in waiting]
    story_cache: dict[str, Any] = {}
    sources: dict[str, str] = {}
    if stories:
        sources = _story_sources(stories)
        story_cache = _story_cache(ctx, cache, set(sources.values()))
    early: tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]] | None = None
    early_counts = _counts()
    if interviews and at_once:
        with ThreadPoolExecutor(max_workers=2) as pool:
            story_future = pool.submit(
                _summarize_stories, ctx, config, at_once, actions, story_cache, {},
                early_counts, deadline, started, log,
            )  # fmt: skip
            actions, fresh, descriptions = _summarize_interviews(
                ctx, config, interviews, actions, cache, counts, deadline, started, log
            )
            early = story_future.result()
    elif interviews:
        actions, fresh, descriptions = _summarize_interviews(
            ctx, config, interviews, actions, cache, counts, deadline, started, log
        )
    story_fresh: dict[str, Any] = {}
    results: dict[str, dict[str, Any]] = {}
    if early is not None:
        _early_actions, story_fresh, results = early
        for action_id, result in results.items():
            actions = s.apply_story_result(actions, action_id, result)
        for key, value in early_counts.items():
            if key.startswith("stories_") or key in (
                "retried", "input_tokens", "output_tokens", "cache_read_tokens",
                "cache_write_tokens",
            ):  # fmt: skip
                counts[key] += value
        counts["cost_usd"] = round(counts["cost_usd"] + early_counts["cost_usd"], 8)
        remaining = waiting
    else:
        remaining = stories
    if remaining:
        actions, more_fresh, more_results = _summarize_stories(
            ctx, config, remaining, actions, story_cache, descriptions, counts, deadline,
            started, log,
        )  # fmt: skip
        if early is not None:
            counts["stories_requested"] = len(stories)
        story_fresh.update(more_fresh)
        results.update(more_results)
    if stories:
        by_source: dict[str, dict[str, Any]] = {}
        for key, entry in story_fresh.items():
            source = sources.get(key)
            if source is None:
                fresh[key] = entry
            else:
                by_source.setdefault(source, {})[key] = entry
        for source, entries in by_source.items():
            try:
                _store(ctx, entries, log, group=source)
            except (StateConflictExhausted, StateTooLarge) as exc:
                # Best effort, like the write-back: a lost cache write costs at most one
                # repeat call later, never the run.
                log.warning(
                    "summarize-live-interview: story summary cache not kept",
                    extra={"source_asset_id": source, "error": f"{type(exc).__name__}: {exc}"},
                )
        _write_back(ctx, stories, results, descriptions, log)
        now = _now()
        known = {str(a.get("id")) for a in actions}
        for action in stories:
            result = results.get(str(action["id"])) or {}
            summary = str(result.get("summary") or "").strip()
            if result.get("status") != s.SUMMARIZED or not summary:
                continue
            for proposal in _propose(ctx, action, summary, min_score, now, log):
                if proposal["id"] not in known:
                    known.add(proposal["id"])
                    actions.append(proposal)
                    counts["story_proposals"] += 1
    _store(ctx, fresh, log)
    counts["latency_ms"] = int(round((_monotonic() - started) * 1000))
    return NodeOutput(data={"pending_actions": actions, "summaries": counts})
