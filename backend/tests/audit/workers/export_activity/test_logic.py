"""Unit tests for the export worker's paging/rendering logic."""

import csv
import io
import json

import pytest

from audit.workers.export_activity import logic


def _doc(i: int) -> dict:
    return {
        "event_id": f"evt-{i}",
        "tenant_id": "tenant-1",
        "source": "media-lake.teams",
        "detail_type": "TeamDeleted",
        "actor_id": "user:u-1",
        "actor_label": "Ann Smith",
        "action_type": "deleted",
        "resource_type": "team",
        "resource_id": f"team-{i}",
        "severity": "warning",
        "summary": "Ann Smith deleted team",
        "timestamp": f"2026-01-01T00:00:{i:02d}Z",
        "detail": {"team_id": f"team-{i}"},
    }


def _pager(pages: list[list[dict]]):
    """fetch_page stub: yields the given pages, then signals the end."""
    state = {"i": 0}

    def fetch(search_after):
        if state["i"] >= len(pages):
            return [], None
        page = pages[state["i"]]
        state["i"] += 1
        more = state["i"] < len(pages)
        return page, ["sort"] if more else None

    return fetch


class TestIterRows:
    def test_streams_every_page(self):
        rows = list(logic.iter_rows(_pager([[_doc(1), _doc(2)], [_doc(3)]])))
        assert [r["event_id"] for r in rows] == ["evt-1", "evt-2", "evt-3"]

    def test_stops_at_the_row_ceiling(self, monkeypatch):
        monkeypatch.setattr(logic, "MAX_EXPORT_ROWS", 3)
        endless = _pager([[_doc(i) for i in range(10)]])
        rows = list(logic.iter_rows(endless))
        assert len(rows) == 3

    def test_ceiling_mid_page_reports_truncated(self, monkeypatch):
        monkeypatch.setattr(logic, "MAX_EXPORT_ROWS", 3)
        stats: dict = {"truncated": False}
        rows = list(logic.iter_rows(_pager([[_doc(i) for i in range(10)]]), stats))
        assert len(rows) == 3
        assert stats["truncated"] is True

    def test_exactly_the_ceiling_is_complete_not_truncated(self, monkeypatch):
        """A result of exactly MAX_EXPORT_ROWS with nothing behind it is a full
        export; reporting it truncated would be a false alarm in the UI."""
        monkeypatch.setattr(logic, "MAX_EXPORT_ROWS", 3)
        stats: dict = {"truncated": False}
        rows = list(logic.iter_rows(_pager([[_doc(1), _doc(2), _doc(3)]]), stats))
        assert len(rows) == 3
        assert stats["truncated"] is False

    def test_ceiling_at_page_boundary_peeks_the_next_page(self, monkeypatch):
        """The ceiling landing exactly on a page edge with a live cursor cannot
        decide truncation locally — one extra fetch answers it either way."""
        monkeypatch.setattr(logic, "MAX_EXPORT_ROWS", 3)

        # More rows exist behind the boundary -> truncated.
        stats: dict = {"truncated": False}
        pages = [[_doc(1), _doc(2), _doc(3)], [_doc(4)]]
        rows = list(logic.iter_rows(_pager(pages), stats))
        assert len(rows) == 3
        assert stats["truncated"] is True

        # The cursor was live but the next page is empty -> complete.
        def exact_then_empty(search_after):
            if search_after is None:
                return [_doc(1), _doc(2), _doc(3)], ["sort"]
            return [], None

        stats = {"truncated": False}
        rows = list(logic.iter_rows(exact_then_empty, stats))
        assert len(rows) == 3
        assert stats["truncated"] is False


class TestRenderCsv:
    def test_header_then_rows_with_detail_as_json(self):
        body, count = logic.render_csv(iter([_doc(1)]))
        assert count == 1
        reader = csv.DictReader(io.StringIO(body.decode()))
        (row,) = list(reader)
        assert row["event_id"] == "evt-1"
        assert row["actor_label"] == "Ann Smith"
        assert json.loads(row["detail"]) == {"team_id": "team-1"}

    def test_missing_fields_render_empty_not_crash(self):
        """An un-annotated event has no semantic fields; its export row must
        still be written."""
        body, count = logic.render_csv(
            iter([{"event_id": "evt-x", "detail_type": "Legacy", "detail": {}}])
        )
        reader = csv.DictReader(io.StringIO(body.decode()))
        (row,) = list(reader)
        assert count == 1
        assert row["actor_id"] == ""


class TestRenderNdjson:
    def test_one_full_document_per_line(self):
        body, count = logic.render_ndjson(iter([_doc(1), _doc(2)]))
        lines = body.decode().splitlines()
        assert count == 2
        assert [json.loads(line)["event_id"] for line in lines] == ["evt-1", "evt-2"]


class TestRegistry:
    @pytest.mark.parametrize("fmt", ["csv", "ndjson"])
    def test_every_format_has_a_renderer_and_content_type(self, fmt):
        assert fmt in logic.RENDERERS
        assert fmt in logic.CONTENT_TYPES
