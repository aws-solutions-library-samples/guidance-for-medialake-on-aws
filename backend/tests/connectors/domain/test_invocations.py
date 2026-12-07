"""Worker invocation-stream parsing, filtering, and failure-first sort (pure)."""

from connectors.domain.invocations import (
    filter_invocations,
    parse_invocation_row,
    shape_invocations,
    sort_failure_first,
)


def _row(**kw) -> dict:
    base = {
        "@timestamp": "2026-07-08 10:00:00.000",
        "invocation_object_key": "videos/a.mp4",
        "invocation_origin": "realtime",
        "invocation_outcome": "ingested",
        "invocation_error_code": "",
        "invocation_duration_ms": "42.5",
    }
    base.update(kw)
    return base


class TestParseRow:
    def test_success_row_shapes_fields(self):
        entry = parse_invocation_row(_row())
        assert entry["objectKey"] == "videos/a.mp4"
        assert entry["origin"] == "realtime"
        assert entry["outcome"] == "ingested"
        assert entry["errorCode"] is None
        assert entry["errorClass"] is None
        assert entry["durationMs"] == 42.5

    def test_failure_row_classifies_error(self):
        entry = parse_invocation_row(
            _row(invocation_outcome="failed", invocation_error_code="ACCESS_DENIED")
        )
        assert entry["outcome"] == "failed"
        assert entry["errorCode"] == "ACCESS_DENIED"
        assert entry["errorClass"] == "delivery"
        assert entry["retryability"] == "terminal"

    def test_blank_duration_is_none(self):
        assert parse_invocation_row(_row(invocation_duration_ms=""))["durationMs"] is None


class TestFilter:
    _ENTRIES = [
        parse_invocation_row(_row(invocation_object_key="a.mp4", invocation_origin="realtime")),
        parse_invocation_row(
            _row(
                invocation_object_key="b.wav",
                invocation_origin="sync",
                invocation_outcome="failed",
                invocation_error_code="ASSET_SERVICE_ERROR",
            )
        ),
    ]

    def test_filter_by_outcome(self):
        assert len(filter_invocations(self._ENTRIES, outcome="failed")) == 1

    def test_filter_by_origin(self):
        assert len(filter_invocations(self._ENTRIES, origin="sync")) == 1

    def test_filter_by_error_class(self):
        out = filter_invocations(self._ENTRIES, error_class="processing")
        assert len(out) == 1
        assert out[0]["objectKey"] == "b.wav"

    def test_object_key_search_is_case_insensitive(self):
        assert len(filter_invocations(self._ENTRIES, object_key_search="B.WA")) == 1


class TestSortFailureFirst:
    def test_failures_come_first(self):
        entries = [
            parse_invocation_row(_row(invocation_object_key="ok.mp4")),
            parse_invocation_row(
                _row(
                    invocation_object_key="bad.mp4",
                    invocation_outcome="failed",
                    invocation_error_code="TIMEOUT",
                )
            ),
        ]
        out = sort_failure_first(entries)
        assert out[0]["objectKey"] == "bad.mp4"

    def test_newest_first_within_group(self):
        entries = [
            parse_invocation_row(
                _row(
                    **{"@timestamp": "2026-07-08 09:00:00.000", "invocation_object_key": "old.mp4"}
                )
            ),
            parse_invocation_row(
                _row(
                    **{"@timestamp": "2026-07-08 11:00:00.000", "invocation_object_key": "new.mp4"}
                )
            ),
        ]
        out = sort_failure_first(entries)
        assert out[0]["objectKey"] == "new.mp4"


class TestShapePipeline:
    def test_parse_filter_sort_and_limit(self):
        rows = [
            _row(invocation_object_key="ok.mp4"),
            _row(
                invocation_object_key="bad.mp4",
                invocation_outcome="failed",
                invocation_error_code="TIMEOUT",
            ),
        ]
        out = shape_invocations(rows, limit=10)
        # Failure-first.
        assert out[0]["objectKey"] == "bad.mp4"
        assert len(out) == 2

    def test_limit_bounds_result(self):
        rows = [_row(invocation_object_key=f"{i}.mp4") for i in range(5)]
        assert len(shape_invocations(rows, limit=2)) == 2
