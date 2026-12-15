"""3.7.0: a throttled EventsV2 entry is retried, not dropped.

A full sync of 5,088 objects on dev dropped 220 ObjectIngested events to
EventsV2 Throttling: the connector published once and only logged the failure,
so those assets never started their pipelines.
"""

from __future__ import annotations

from unittest.mock import patch


class V2:
    def __init__(self, fail_times):
        self.fail_times, self.calls = fail_times, 0

    def put_events(self, **kw):
        self.calls += 1
        n = len(kw["Entries"])
        if self.calls <= self.fail_times:
            return {
                "FailedEntryCount": n,
                "Entries": [{"ErrorCode": "Throttling", "ErrorMessage": "Failed"}] * n,
            }
        return {"FailedEntryCount": 0, "Entries": [{"EventId": f"e{i}"} for i in range(n)]}


def _entries():
    return [
        {
            "Source": "media-lake.connectors",
            "DetailType": "ObjectIngested",
            "Detail": '{"tenant_id": "t1"}',
        }
    ]


def test_a_throttled_entry_is_retried_until_accepted():
    import src.handler as h

    v2 = V2(fail_times=3)
    with (
        patch.object(h.worker_runtime, "EVENT_BUS_ARN", "arn:aws:events:us-east-1:1:event-busv2/b/x"),
        patch.object(h.event_publisher, "_events_v2_client", v2),
        patch("time.sleep") as sleep,
    ):
        r = h._put_connector_events(Entries=_entries())
    assert r["FailedEntryCount"] == 0 and v2.calls == 4 and sleep.call_count == 3


def test_retries_stop_and_report_the_failure():
    import src.handler as h

    v2 = V2(fail_times=99)
    with (
        patch.object(h.worker_runtime, "EVENT_BUS_ARN", "arn:aws:events:us-east-1:1:event-busv2/b/x"),
        patch.object(h.event_publisher, "_events_v2_client", v2),
        patch("time.sleep"),
    ):
        r = h._put_connector_events(Entries=_entries())
    assert r["FailedEntryCount"] == 1 and 2 <= v2.calls <= 8
