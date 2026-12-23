"""Per-turn token usage for the AG-UI run path, collected from the agent that ran.

WHY THIS EXISTS
---------------
Cost reporting silently reported nothing for every interactive turn. The AG-UI
path read usage off the ``Agent`` object it had built:

    turn_usage = _extract_usage(agent, duration_ms)   # always {0, 0}

but ``ag-ui-strands`` does not run that object. It introspects the agent handed
to it (``_extract_agent_kwargs``) and constructs its OWN
``strands.Agent`` per ``thread_id``, then drives that one. The template agent's
``event_loop_metrics`` therefore never advances past zero. With both token counts
at zero, ``_post_cost_facts`` skipped the ``model_tokens`` fact, the facts list
came out empty, and the ingestion route was never called — so every invocation
recorded ``cost_amount = None`` and no ``COSTFACT`` row existed to price. Verified
in two deployed environments: zero cost facts, and the runtime log carrying
"No measurable cost for this turn — nothing to report" on turns that had in fact
spent tokens.

The fix cannot be "read the metrics off the other agent", because that agent is
private to the library (``_agents_by_thread``). It is a hook: ``ag-ui-strands``
takes hook providers as a dedicated constructor argument and forwards them to
every per-thread agent it builds, documenting that this exists so that
"observability / loop-cap / policy-enforcement" hooks actually fire. A hook
travels with the agent the library builds, which is precisely the thing the old
code could not reach.

WHY THE BASELINE IS TAKEN AT ``BeforeInvocationEvent``
------------------------------------------------------
``event_loop_metrics.accumulated_usage`` is CUMULATIVE for the life of an agent,
and the library caches one agent per ``thread_id``. Anchoring the baseline
anywhere earlier than the turn — agent construction, say — makes the second turn
on a thread report the sum of both turns as its own cost. Verified against the
real libraries: with an init-time baseline the second turn reported 200/40 where
the truth was 100/20; anchored at ``BeforeInvocationEvent`` it reports 100/20.

Today ``server.py`` builds a fresh wrapper per turn, so each turn gets a fresh
agent whose cumulative total starts at zero and any anchor would look correct.
That is a property of the caller, not a guarantee — caching the wrapper per
thread is an obvious future optimization, and it would silently double every
cost. The per-turn anchor is what makes this module correct independently of
that choice.

NO BASE CLASS ON PURPOSE
------------------------
``HookRegistry.add_hook`` only calls ``hook.register_hooks(registry)`` and
``HookProvider`` is a ``runtime_checkable`` ``Protocol``, so subclassing buys
nothing and would drag a ``strands`` import to module scope — which the unit-test
harness stubs. The event classes are imported inside
:meth:`UsageCollector.register_hooks`, the one method only the real library
calls, so this module imports cleanly under the stubs and its arithmetic stays
directly testable.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("interface-agent.usage")

#: Strands publishes token counts in camelCase on ``accumulated_usage``.
_INPUT_KEY = "inputTokens"
_OUTPUT_KEY = "outputTokens"
_TOTAL_KEY = "totalTokens"
_CACHE_READ_KEY = "cacheReadInputTokens"
_CACHE_WRITE_KEY = "cacheWriteInputTokens"


def _cumulative_usage(agent: Any) -> tuple[int, int, int] | None:
    """Read an agent's lifetime token totals, or None when unreadable.

    None and ``(0, 0, 0)`` mean different things and are kept distinct: the first
    is "this object does not expose metrics" (a library change, worth a log line),
    the second is "it ran and spent nothing" (ordinary).
    """
    metrics = getattr(agent, "event_loop_metrics", None)
    accumulated = getattr(metrics, "accumulated_usage", None) if metrics is not None else None
    if not isinstance(accumulated, dict):
        return None

    def _int(key: str) -> int:
        value = accumulated.get(key)
        return int(value) if isinstance(value, (int, float)) else 0

    return _int(_INPUT_KEY), _int(_OUTPUT_KEY), _int(_TOTAL_KEY)


def _cumulative_cache(agent: Any) -> tuple[int, int]:
    """Lifetime prompt-cache reads and writes, ``(0, 0)`` when absent or unreadable.

    Bedrock's ``inputTokens`` counts only the input it did NOT read from or write to
    the prompt cache, so with caching on these must be read too or a turn's input
    looks almost free.
    """
    metrics = getattr(agent, "event_loop_metrics", None)
    accumulated = getattr(metrics, "accumulated_usage", None) if metrics is not None else None
    if not isinstance(accumulated, dict):
        return 0, 0

    def _int(key: str) -> int:
        value = accumulated.get(key)
        return int(value) if isinstance(value, (int, float)) else 0

    return _int(_CACHE_READ_KEY), _int(_CACHE_WRITE_KEY)


class UsageCollector:
    """Collects one turn's token usage from whichever agent Strands actually ran.

    One instance per turn. Register it with ``hooks=[collector]`` on the AG-UI
    wrapper and read :meth:`usage` after the run completes.
    """

    def __init__(self) -> None:
        #: agent identity -> lifetime totals when this turn began.
        self._baselines: dict[int, tuple[int, int, int]] = {}
        self._cache_baselines: dict[int, tuple[int, int]] = {}
        self._cache_read = 0
        self._cache_write = 0
        self._input = 0
        self._output = 0
        self._total = 0
        #: True once any agent's metrics were successfully read this turn. Lets the
        #: caller tell "spent nothing" apart from "never observed anything", which
        #: is the difference between a free turn and a broken integration.
        self._observed = False

    # -- hook wiring ---------------------------------------------------------

    def register_hooks(self, registry: Any, **_kwargs: Any) -> None:
        """Subscribe to the three points that bound and measure a turn."""
        from strands.hooks import (  # noqa: PLC0415 - see module docstring
            AfterInvocationEvent,
            AfterModelCallEvent,
            BeforeInvocationEvent,
        )

        registry.add_callback(BeforeInvocationEvent, self.on_turn_start)
        # Both, deliberately. AfterModelCall keeps the running total correct for a
        # multi-step turn even if the turn later fails, and AfterInvocation is the
        # authoritative end-of-turn read. Each is idempotent — they recompute the
        # same delta rather than adding to it — so observing twice cannot
        # double-count.
        registry.add_callback(AfterModelCallEvent, self.on_progress)
        registry.add_callback(AfterInvocationEvent, self.on_progress)

    # -- callbacks (invoked by Strands; also called directly by tests) -------

    def on_turn_start(self, event: Any) -> None:
        """Anchor this turn's baseline at the agent's current lifetime totals."""
        self.anchor(getattr(event, "agent", None))

    def on_progress(self, event: Any) -> None:
        """Recompute this turn's usage as the delta from the anchor."""
        self.observe(getattr(event, "agent", None))

    # -- mechanics -----------------------------------------------------------

    def anchor(self, agent: Any) -> None:
        """Record where ``agent``'s counters stood before this turn's work."""
        if agent is None:
            return
        cumulative = _cumulative_usage(agent)
        if cumulative is None:
            logger.warning(
                "Agent exposes no readable event_loop_metrics.accumulated_usage — "
                "this turn's token usage cannot be measured and its spend will be "
                "reported as unmeasurable rather than as zero"
            )
            return
        self._baselines[id(agent)] = cumulative
        self._cache_baselines[id(agent)] = _cumulative_cache(agent)

    def observe(self, agent: Any) -> None:
        """Set this turn's usage to ``agent``'s totals minus the anchor."""
        if agent is None:
            return
        cumulative = _cumulative_usage(agent)
        if cumulative is None:
            return
        base = self._baselines.get(id(agent), (0, 0, 0))
        # Clamped at zero: a negative delta would mean the counters went
        # backwards, and a negative token count must never reach a cost fact.
        self._input = max(cumulative[0] - base[0], 0)
        self._output = max(cumulative[1] - base[1], 0)
        self._total = max(cumulative[2] - base[2], 0)
        read, write = _cumulative_cache(agent)
        cache_base = self._cache_baselines.get(id(agent), (0, 0))
        self._cache_read = max(read - cache_base[0], 0)
        self._cache_write = max(write - cache_base[1], 0)
        self._observed = True

    # -- results -------------------------------------------------------------

    @property
    def observed(self) -> bool:
        """Whether any agent's metrics were read during this turn."""
        return self._observed

    def usage(self, duration_ms: int = 0) -> dict[str, int]:
        """This turn's usage in the snake_case shape the cost path consumes.

        ``input_tokens`` is every input token the model processed, cached or not, so
        the cost path (which prices input at one rate) never under-reports a cached
        turn. ``cache_read_tokens`` and ``cache_write_tokens`` say how much of it the
        prompt cache served or stored; ``uncached_input_tokens`` is the rest.
        """
        return {
            "input_tokens": self._input + self._cache_read + self._cache_write,
            "uncached_input_tokens": self._input,
            "cache_read_tokens": self._cache_read,
            "cache_write_tokens": self._cache_write,
            "output_tokens": self._output,
            "total_tokens": self._total,
            "duration_ms": max(int(duration_ms), 0),
        }
