"""Token usage must be measured from the agent that RAN, per turn.

WHY THIS TEST EXISTS
--------------------
Every interactive turn reported no spend at all. `_extract_usage(agent, ...)` read
`event_loop_metrics.accumulated_usage` off the Agent this container builds, but
`ag-ui-strands` does not run that object — it introspects it and constructs its
own `strands.Agent` per thread. The template's counters therefore stayed at zero,
`_post_cost_facts` skipped the `model_tokens` fact because both counts were zero,
the facts list came out empty, and the ingestion route was never called. Verified
in two deployed environments: zero COSTFACT rows and "No measurable cost for this
turn" on turns that had spent tokens.

The existing `test_cost_reporting.py` passed throughout, because every case there
hands `_post_cost_facts` a usage dict it built itself. The broken step was the one
that OBTAINS usage, and nothing covered it. These tests cover that step.

`accumulated_usage` is CUMULATIVE per agent, and the library caches one agent per
thread, so the arithmetic — not just the plumbing — is what makes a second turn
report its own cost instead of the running total. That is asserted directly.
"""

from __future__ import annotations

import types

from usage_collector import UsageCollector, _cumulative_usage


def _agent(inp: int, out: int, total: int | None = None):
    """A stand-in exposing metrics the way strands.Agent does."""
    metrics = types.SimpleNamespace(
        accumulated_usage={
            "inputTokens": inp,
            "outputTokens": out,
            "totalTokens": total if total is not None else inp + out,
        }
    )
    return types.SimpleNamespace(event_loop_metrics=metrics)


def _set(agent, inp: int, out: int, total: int | None = None) -> None:
    agent.event_loop_metrics.accumulated_usage = {
        "inputTokens": inp,
        "outputTokens": out,
        "totalTokens": total if total is not None else inp + out,
    }


def _event(agent):
    return types.SimpleNamespace(agent=agent)


class TestOneTurnOnAFreshAgent:
    def test_it_reports_what_the_turn_spent(self):
        collector = UsageCollector()
        agent = _agent(0, 0)

        collector.on_turn_start(_event(agent))
        _set(agent, 137, 42)
        collector.on_progress(_event(agent))

        usage = collector.usage(duration_ms=1500)
        assert usage["input_tokens"] == 137
        assert usage["output_tokens"] == 42
        assert usage["total_tokens"] == 179
        assert usage["duration_ms"] == 1500

    def test_a_multi_step_turn_reports_the_total_not_the_last_step(self):
        collector = UsageCollector()
        agent = _agent(0, 0)
        collector.on_turn_start(_event(agent))

        # Two model calls in one turn; accumulated_usage grows across both.
        _set(agent, 100, 20)
        collector.on_progress(_event(agent))
        _set(agent, 250, 55)
        collector.on_progress(_event(agent))

        usage = collector.usage()
        assert (usage["input_tokens"], usage["output_tokens"]) == (250, 55)

    def test_observing_twice_does_not_double_count(self):
        # on_progress is registered for BOTH AfterModelCall and AfterInvocation, so
        # the end of a single-step turn fires it twice with identical counters. It
        # recomputes a delta rather than accumulating, which is what makes that safe.
        collector = UsageCollector()
        agent = _agent(0, 0)
        collector.on_turn_start(_event(agent))
        _set(agent, 90, 10)

        collector.on_progress(_event(agent))
        collector.on_progress(_event(agent))

        assert collector.usage()["input_tokens"] == 90


class TestASecondTurnOnAReusedAgent:
    """The regression that an init-time baseline would reintroduce."""

    def test_the_second_turn_reports_only_itself(self):
        collector = UsageCollector()
        agent = _agent(0, 0)

        collector.on_turn_start(_event(agent))
        _set(agent, 100, 20)
        collector.on_progress(_event(agent))
        assert collector.usage()["input_tokens"] == 100

        # Same agent, second turn. Its lifetime counters keep climbing.
        collector.on_turn_start(_event(agent))
        _set(agent, 200, 40)
        collector.on_progress(_event(agent))

        usage = collector.usage()
        assert usage["input_tokens"] == 100, "reported the running total, not this turn"
        assert usage["output_tokens"] == 20
        assert usage["total_tokens"] == 120

    def test_two_agents_are_tracked_independently(self):
        # A turn can involve more than one agent identity; a shared baseline would
        # charge one agent's tokens against the other.
        collector = UsageCollector()
        first, second = _agent(1000, 500), _agent(0, 0)

        collector.on_turn_start(_event(first))
        collector.on_turn_start(_event(second))

        _set(second, 30, 5)
        collector.on_progress(_event(second))

        assert collector.usage()["input_tokens"] == 30


class TestUnmeasurableIsNotZero:
    def test_an_agent_without_metrics_leaves_the_turn_unobserved(self):
        # The caller logs an error on this, because a turn whose usage was never
        # readable is a broken integration and looks exactly like a free turn.
        collector = UsageCollector()
        collector.on_turn_start(_event(types.SimpleNamespace()))
        collector.on_progress(_event(types.SimpleNamespace()))

        assert collector.observed is False
        assert collector.usage()["input_tokens"] == 0

    def test_a_real_read_marks_the_turn_observed(self):
        collector = UsageCollector()
        agent = _agent(0, 0)
        collector.on_turn_start(_event(agent))
        collector.on_progress(_event(agent))

        assert collector.observed is True

    def test_a_missing_agent_on_the_event_is_survivable(self):
        collector = UsageCollector()
        collector.on_turn_start(types.SimpleNamespace(agent=None))
        collector.on_progress(types.SimpleNamespace(agent=None))
        assert collector.observed is False

    def test_a_non_dict_accumulated_usage_reads_as_unreadable(self):
        agent = types.SimpleNamespace(
            event_loop_metrics=types.SimpleNamespace(accumulated_usage=None)
        )
        assert _cumulative_usage(agent) is None

    def test_non_numeric_counters_are_treated_as_zero_not_crashed(self):
        agent = types.SimpleNamespace(
            event_loop_metrics=types.SimpleNamespace(
                accumulated_usage={"inputTokens": None, "outputTokens": "12"}
            )
        )
        assert _cumulative_usage(agent) == (0, 0, 0)


class TestCountersNeverGoNegative:
    def test_a_backwards_counter_clamps_to_zero(self):
        # If the library ever reset counters mid-turn the delta would go negative,
        # and a negative token count must never reach a cost fact.
        collector = UsageCollector()
        agent = _agent(500, 100)
        collector.on_turn_start(_event(agent))
        _set(agent, 10, 2)
        collector.on_progress(_event(agent))

        usage = collector.usage()
        assert usage["input_tokens"] == 0
        assert usage["output_tokens"] == 0

    def test_a_negative_duration_clamps_to_zero(self):
        assert UsageCollector().usage(duration_ms=-5)["duration_ms"] == 0


class TestTheShapeMatchesTheCostPath:
    def test_it_returns_the_snake_case_keys_post_cost_facts_reads(self):
        # _post_cost_facts reads input_tokens/output_tokens; the invocation
        # completion route reads those plus duration_ms. A camelCase key here
        # would silently price the turn at zero — the original bug's signature.
        usage = UsageCollector().usage(duration_ms=1)
        assert set(usage) == {
            "input_tokens",
            "uncached_input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "total_tokens",
            "duration_ms",
        }
        assert all(isinstance(v, int) for v in usage.values())


class TestItRegistersForTheRightEvents:
    def test_it_subscribes_turn_start_and_both_progress_points(self):
        # Registration is duck-typed by Strands (add_hook just calls
        # register_hooks), so this asserts the subscription set rather than a base
        # class. The event classes come from the real strands.hooks module.
        recorded: list[tuple[str, object]] = []

        class Registry:
            def add_callback(self, event_cls, cb):
                recorded.append((event_cls.__name__, cb))

        collector = UsageCollector()
        collector.register_hooks(Registry())

        names = {name for name, _ in recorded}
        assert names == {
            "BeforeInvocationEvent",
            "AfterModelCallEvent",
            "AfterInvocationEvent",
        }
        by_name = dict(recorded)
        assert by_name["BeforeInvocationEvent"] == collector.on_turn_start
        assert by_name["AfterModelCallEvent"] == collector.on_progress
        assert by_name["AfterInvocationEvent"] == collector.on_progress
