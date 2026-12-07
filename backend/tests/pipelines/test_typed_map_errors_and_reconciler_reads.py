"""Regression tests for map-config error typing, map-run-id caching and the
coverage reconciler's reads.

Each class states the defect it pins and why the old behaviour was worse than it
looked.
"""

from __future__ import annotations

import importlib
from typing import Any
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# map_config must raise MapConfigError, never a bare ValueError
# ---------------------------------------------------------------------------


def _valid_map_configuration(**overrides: Any) -> dict[str, Any]:
    """A configuration that parses, so each test changes exactly one thing."""
    base: dict[str, Any] = {
        "items_path": "$.items",
        "chunking": {"strategy": "size", "chunk_size": 10},
        "processor": {"node_instance_id": "n_proc"},
    }
    base.update(overrides)
    return base


class TestMapConfigRaisesOnlyMapConfigError:
    """`parse_map_items_config` documents "raises MapConfigError with the

    offending rule". `configuration` is unvalidated author JSON, and the numeric
    fields used to reach a bare `int(...)`, so a string where a number belonged
    escaped as a plain ValueError. That is not cosmetic: MapConfigError subclasses
    ValueError (not the reverse), so `except MapConfigError` at the deploy call
    site did NOT catch it, and the deploy stranded the pipeline row mid-provision.
    """

    @pytest.fixture(autouse=True)
    def _module(self):
        from domain import map_config

        self.map_config = importlib.reload(map_config)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("max_concurrency", "five"),
            ("max_concurrency", [5]),
            ("max_concurrency", {"n": 5}),
            ("max_concurrency", True),
            ("max_iterations", "lots"),
            ("max_iterations", 12.5),
            ("initial_jitter_ms", "soon"),
        ],
    )
    def test_non_numeric_values_raise_map_config_error(self, field: str, value: Any) -> None:
        with pytest.raises(self.map_config.MapConfigError) as excinfo:
            self.map_config.parse_map_items_config(_valid_map_configuration(**{field: value}))
        # The message names the offending field, per the module's contract.
        assert field in str(excinfo.value)

    def test_non_numeric_tolerate_percent_raises_map_config_error(self) -> None:
        with pytest.raises(self.map_config.MapConfigError):
            self.map_config.parse_map_items_config(
                _valid_map_configuration(
                    failure_policy={"mode": "tolerate", "tolerate_percent": "most"}
                )
            )

    @pytest.mark.parametrize("key", ["chunking", "processor", "failure_policy", "reduce"])
    def test_non_object_nested_field_raises_map_config_error(self, key: str) -> None:
        # `configuration.get(key) or {}` covered absent/null but not a list or
        # string, which reached `.get(...)` and raised AttributeError.
        with pytest.raises(self.map_config.MapConfigError):
            self.map_config.parse_map_items_config(_valid_map_configuration(**{key: ["nope"]}))

    def test_numeric_strings_are_still_accepted(self) -> None:
        # Coercion is preserved — a JSON author sending "10" is not an error.
        parsed = self.map_config.parse_map_items_config(
            _valid_map_configuration(max_concurrency="10")
        )
        assert parsed.max_concurrency == 10

    def test_whole_floats_are_accepted(self) -> None:
        parsed = self.map_config.parse_map_items_config(
            _valid_map_configuration(max_concurrency=10.0)
        )
        assert parsed.max_concurrency == 10

    def test_valid_configuration_still_parses(self) -> None:
        parsed = self.map_config.parse_map_items_config(_valid_map_configuration())
        assert parsed.items_path == "$.items"
        assert parsed.chunk_size == 10
        assert parsed.processor_instance_id == "n_proc"

    def test_range_rules_are_unchanged(self) -> None:
        with pytest.raises(self.map_config.MapConfigError, match="max_concurrency"):
            self.map_config.parse_map_items_config(_valid_map_configuration(max_concurrency=41))


# ---------------------------------------------------------------------------
# An unresolved map_run_id must not be cached
# ---------------------------------------------------------------------------


class TestMapRunEnrichmentDoesNotCacheNegatives:
    """The cache is module-level and FIFO-evicted only at 256 DISTINCT new keys,

    with no TTL and no refresh on hit. Caching `None` therefore poisoned a key for
    the container's lifetime, so a step row that lands just after the first
    MapIterationStarted — or one transient DynamoDB fault — silently stripped
    `map_run_id`, and with it `chunk_id`, from every later chunk event of that run.
    """

    @pytest.fixture()
    def handler(self, monkeypatch: pytest.MonkeyPatch):
        from workers.sfn_events_ingest import handler as mod

        mod = importlib.reload(mod)
        mod._map_run_cache.clear()
        return mod

    def test_unresolved_lookup_is_retried_on_the_next_event(self, handler, monkeypatch) -> None:
        repo = MagicMock()
        # First call: the step row is not written yet. Second: it is.
        step = MagicMock()
        step.map_run_id = "mr-1"
        repo.get_step_execution.side_effect = [None, step]
        monkeypatch.setattr(handler, "_get_execution_repository", lambda: repo)

        assert handler._resolve_map_run_id("t1", "e1", "MapState", 0) is None
        # The old code returned the cached None here and never called again.
        assert handler._resolve_map_run_id("t1", "e1", "MapState", 0) == "mr-1"
        assert repo.get_step_execution.call_count == 2

    def test_a_transient_lookup_failure_is_retried(self, handler, monkeypatch) -> None:
        repo = MagicMock()
        step = MagicMock()
        step.map_run_id = "mr-2"
        repo.get_step_execution.side_effect = [RuntimeError("throttled"), step]
        monkeypatch.setattr(handler, "_get_execution_repository", lambda: repo)

        assert handler._resolve_map_run_id("t1", "e2", "MapState", 0) is None
        assert handler._resolve_map_run_id("t1", "e2", "MapState", 0) == "mr-2"

    def test_a_resolved_value_is_still_cached(self, handler, monkeypatch) -> None:
        # The cache still has to earn its keep: one read per (execution, state).
        repo = MagicMock()
        step = MagicMock()
        step.map_run_id = "mr-3"
        repo.get_step_execution.return_value = step
        monkeypatch.setattr(handler, "_get_execution_repository", lambda: repo)

        assert handler._resolve_map_run_id("t1", "e3", "MapState", 0) == "mr-3"
        assert handler._resolve_map_run_id("t1", "e3", "MapState", 0) == "mr-3"
        assert repo.get_step_execution.call_count == 1

    def test_the_cache_stays_bounded(self, handler, monkeypatch) -> None:
        repo = MagicMock()
        step = MagicMock()
        step.map_run_id = "mr"
        repo.get_step_execution.return_value = step
        monkeypatch.setattr(handler, "_get_execution_repository", lambda: repo)

        for i in range(handler._MAP_RUN_CACHE_LIMIT + 25):
            handler._resolve_map_run_id("t1", f"e{i}", "MapState", 0)
        assert len(handler._map_run_cache) <= handler._MAP_RUN_CACHE_LIMIT


# ---------------------------------------------------------------------------
# The coverage reconciler's reads
# ---------------------------------------------------------------------------


def _events_response(count: int, *, start: int = 0) -> dict[str, Any]:
    return {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "event_type": f"e{start + i}",
                        "@timestamp": f"2026-01-01T00:00:{i:02d}Z",
                    },
                    "sort": [start + i, f"id-{start + i}"],
                }
                for i in range(count)
            ]
        }
    }


class TestCoverageEventsReadIsPaged:
    """A single `size: 5000` read did not degrade gracefully — it inverted the

    verdict. compute_coverage counts a step whose evidence event is ABSENT as a
    gap, so a truncated read produced `partial`, fired the
    PlaybackCoverageIncomplete alarm on a healthy run, and re-derived the same
    wrong answer on every sweep. The domain's own ceiling budgets ~35k events for
    one execution, seven times the old cap.
    """

    @pytest.fixture()
    def handler(self):
        from workers.playback_coverage_reconciler import handler as mod

        return importlib.reload(mod)

    def test_a_single_short_page_is_one_request(self, handler) -> None:
        os_client = MagicMock()
        os_client.search.return_value = _events_response(3)

        events, complete = handler._fetch_events(os_client, "t1", "e1")

        assert len(events) == 3
        assert complete is True
        assert os_client.search.call_count == 1

    def test_a_full_page_is_followed_with_search_after(self, handler) -> None:
        page = handler._EVENTS_PAGE_SIZE
        os_client = MagicMock()
        os_client.search.side_effect = [
            _events_response(page),
            _events_response(2, start=page),
        ]

        events, complete = handler._fetch_events(os_client, "t1", "e1")

        # Nothing dropped: the old code stopped at the first page.
        assert len(events) == page + 2
        assert complete is True
        assert os_client.search.call_count == 2
        # The second request resumes from the last hit's sort values.
        second_body = os_client.search.call_args_list[1].kwargs["body"]
        assert second_body["search_after"] == [page - 1, f"id-{page - 1}"]

    def test_the_query_sorts_on_a_stable_tiebreaker(self, handler) -> None:
        # search_after needs a total order, or a page boundary inside one
        # millisecond repeats or skips an event.
        os_client = MagicMock()
        os_client.search.return_value = _events_response(1)

        handler._fetch_events(os_client, "t1", "e1")

        sort = os_client.search.call_args.kwargs["body"]["sort"]
        assert sort[0]["@timestamp"]["order"] == "asc"
        assert sort[1]["_id"]["order"] == "asc"

    def test_the_page_ceiling_is_reported_not_absorbed(self, handler, monkeypatch) -> None:
        monkeypatch.setattr(handler, "_EVENTS_MAX_PAGES", 2)
        page = handler._EVENTS_PAGE_SIZE
        os_client = MagicMock()
        os_client.search.side_effect = [
            _events_response(page),
            _events_response(page, start=page),
        ]
        errors: list[str] = []
        monkeypatch.setattr(handler.logger, "error", lambda msg, **kw: errors.append(msg))

        events, complete = handler._fetch_events(os_client, "t1", "e1")

        assert len(events) == page * 2
        assert os_client.search.call_count == 2
        # Silence here is what produced alarms nobody could clear.
        assert errors, "hitting the page ceiling must be logged as an error"
        # And the read is declared incomplete, so no verdict is derived from it.
        assert complete is False

    def test_a_page_without_a_cursor_stops_instead_of_looping(self, handler) -> None:
        page = handler._EVENTS_PAGE_SIZE
        os_client = MagicMock()
        no_cursor = {"hits": {"hits": [{"_source": {"event_type": "e"}} for _ in range(page)]}}
        os_client.search.return_value = no_cursor

        events, complete = handler._fetch_events(os_client, "t1", "e1")

        assert len(events) == page
        assert os_client.search.call_count == 1
        # Cannot resume, so the read is unfinished — not a basis for a verdict.
        assert complete is False

    def test_a_truncated_read_writes_no_verdict(self, handler, monkeypatch) -> None:
        """A truncated read must not persist coverage or alarm on it.

        `compute_coverage` counts absent evidence as a gap, so deriving a verdict
        from a short read reports `partial` on a possibly-healthy run — the exact
        false alarm the paging fix exists to prevent. Reporting the truncation and
        then writing anyway would just move the false alarm one call up.
        """
        monkeypatch.setattr(handler, "_fetch_events", lambda *a, **k: ([], False))
        os_client = MagicMock()
        repo = MagicMock()

        result = handler.verify_execution(
            "t1",
            "e1",
            os_client=os_client,
            repo=repo,
            state_doc={
                "tenant_id": "t1",
                "status": "SUCCEEDED",
                "end_time": "2026-01-01T00:00:00Z",
            },
        )

        assert result is None
        os_client.update.assert_not_called()
        # Left unverified on purpose: coverage stays absent/stale, so the next
        # sweep picks the execution up again.
        repo.list_step_executions.assert_not_called()

    def test_a_complete_read_writes_the_verdict(self, handler, monkeypatch) -> None:
        monkeypatch.setattr(handler, "_fetch_events", lambda *a, **k: ([], True))
        os_client = MagicMock()
        repo = MagicMock()
        repo.list_step_executions.return_value = []

        result = handler.verify_execution(
            "t1",
            "e1",
            os_client=os_client,
            repo=repo,
            state_doc={
                "tenant_id": "t1",
                "status": "SUCCEEDED",
                "end_time": "2026-01-01T00:00:00Z",
            },
        )

        assert result is not None
        os_client.update.assert_called_once()


class TestCoverageSweepSelectsStaleVerifications:
    """The sweep docstring always named three conditions; the query implemented

    two. The missing one is reachable BY DESIGN: a run verified while still
    executing is legitimately scored `complete` and records verified_through_at as
    its newest event, strictly before the eventual end_time. Once terminal, such a
    row had verified_at set AND coverage == complete, so it matched neither
    remaining clause and the repair sweep skipped it forever — in exactly the
    scenario the sweep exists for, a lost ExecutionCompleted delivery.
    """

    @pytest.fixture()
    def handler(self):
        from workers.playback_coverage_reconciler import handler as mod

        return importlib.reload(mod)

    def _sweep_should(self, handler) -> list[dict[str, Any]]:
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        handler.sweep(os_client, MagicMock())
        body = os_client.search.call_args.kwargs["body"]
        return body["query"]["bool"]["should"]

    def test_the_two_original_clauses_remain(self, handler) -> None:
        should = self._sweep_should(handler)
        assert any("must_not" in clause.get("bool", {}) for clause in should)
        assert any(
            clause.get("terms", {}).get("playback.coverage") == ["none", "partial"]
            for clause in should
        )

    def test_a_stale_verification_clause_is_present(self, handler) -> None:
        should = self._sweep_should(handler)
        rendered = str(should)
        assert "verified_through_at" in rendered, (
            "the sweep must select rows verified only through a pre-terminal moment"
        )
        assert "end_time" in rendered

    def test_selection_still_requires_a_terminal_status(self, handler) -> None:
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        handler.sweep(os_client, MagicMock())
        body = os_client.search.call_args.kwargs["body"]
        statuses = body["query"]["bool"]["filter"][0]["terms"]["status_category"]
        assert set(statuses) == {"terminal_success", "terminal_failure", "terminal_neutral"}
        assert body["query"]["bool"]["minimum_should_match"] == 1
