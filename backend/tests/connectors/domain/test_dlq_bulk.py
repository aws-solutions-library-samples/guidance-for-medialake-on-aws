"""DLQ bulk + filter logic at scale (pure)."""

from connectors.domain.dlq_bulk import (
    MAX_BULK_ITEMS,
    matches_filter,
    normalize_filter,
    summarize_results,
    within_time_window,
)


class TestNormalizeFilter:
    def test_keeps_known_keys_drops_unknown_and_empty(self):
        out = normalize_filter(
            {
                "status": "pending",
                "errorCode": "",
                "origin": "realtime",
                "bogus": "x",
                "retryability": None,
            }
        )
        assert out == {"status": "pending", "origin": "realtime"}

    def test_none_is_empty(self):
        assert normalize_filter(None) == {}


class TestMatchesFilter:
    _ITEM = {
        "status": "pending",
        "error_code": "ACCESS_DENIED",
        "origin": "realtime",
        "retryability": "terminal",
    }

    def test_all_clauses_must_match(self):
        assert matches_filter(self._ITEM, {"status": "pending", "origin": "realtime"}) is True
        assert matches_filter(self._ITEM, {"status": "resolved"}) is False

    def test_error_code_maps_to_item_field(self):
        assert matches_filter(self._ITEM, {"errorCode": "ACCESS_DENIED"}) is True
        assert matches_filter(self._ITEM, {"errorCode": "TIMEOUT"}) is False

    def test_empty_filter_matches_everything(self):
        assert matches_filter(self._ITEM, {}) is True


class TestTimeWindow:
    def test_open_ended_when_no_since(self):
        assert within_time_window({"last_seen_at": "2026-01-01"}, None) is True

    def test_at_or_after_since(self):
        item = {"last_seen_at": "2026-07-05T00:00:00Z"}
        assert within_time_window(item, "2026-07-01T00:00:00Z") is True
        assert within_time_window(item, "2026-07-10T00:00:00Z") is False


class TestSummarize:
    def test_counts_by_outcome(self):
        results = [
            {"outcome": "replayed"},
            {"outcome": "replayed"},
            {"outcome": "failed"},
            {"outcome": "skipped"},
        ]
        assert summarize_results(results) == {
            "total": 4,
            "replayed": 2,
            "discarded": 0,
            "failed": 1,
            "skipped": 1,
        }


def test_bulk_cap_is_bounded():
    assert 0 < MAX_BULK_ITEMS <= 1000
