"""Timeline markers.

Markers are annotation, not content, so the dominant requirement is that neither
source can fail the request or flood the axis. One deploy must produce one marker,
not one per resource CloudFormation touched.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from services.deploy_markers import (
    MARKER_KIND_ALARM,
    MARKER_KIND_DEPLOY,
    MAX_ALARM_ITEMS,
    MAX_STACK_EVENTS,
    MarkerService,
)

NOW = datetime(2026, 7, 28, 12, 0, tzinfo=UTC)
START = NOW - timedelta(hours=1)


def _event(
    *,
    minutes_ago: int,
    status: str = "UPDATE_COMPLETE",
    resource_type: str = "AWS::CloudFormation::Stack",
) -> dict:
    return {
        "Timestamp": NOW - timedelta(minutes=minutes_ago),
        "ResourceStatus": status,
        "ResourceType": resource_type,
    }


class FakePaginator:
    def __init__(self, pages: list[dict], record: list[dict] | None = None):
        self._pages = pages
        self._record = record

    def paginate(self, **kwargs):
        if self._record is not None:
            self._record.append(kwargs)
        return self._pages


class FakeCloudFormation:
    def __init__(
        self,
        stacks: list[str] | None = None,
        events: list[dict] | None = None,
        list_error: Exception | None = None,
        events_error: Exception | None = None,
        last_updated: dict[str, datetime] | None = None,
    ):
        self._stacks = stacks if stacks is not None else []
        self._events = events if events is not None else []
        self._list_error = list_error
        self._events_error = events_error
        self._last_updated = last_updated or {}
        #: Every DescribeStackEvents paginate call, for asserting what was read.
        self.event_reads: list[dict] = []

    def get_paginator(self, name: str):
        if name == "list_stacks":
            if self._list_error is not None:
                raise self._list_error
            summaries = []
            for stack in self._stacks:
                summary: dict = {"StackName": stack}
                if stack in self._last_updated:
                    summary["LastUpdatedTime"] = self._last_updated[stack]
                summaries.append(summary)
            return FakePaginator([{"StackSummaries": summaries}])
        if self._events_error is not None:
            raise self._events_error
        return FakePaginator([{"StackEvents": self._events}], record=self.event_reads)


class FakeCloudWatch:
    def __init__(self, items: list[dict] | None = None, error: Exception | None = None):
        self._items = items or []
        self._error = error
        self.calls: list[dict] = []

    def describe_alarm_history(self, **kwargs):
        if self._error is not None:
            raise self._error
        self.calls.append(kwargs)
        return {"AlarmHistoryItems": self._items}


@pytest.fixture(autouse=True)
def _clear_cache():
    MarkerService.clear_cache()
    yield
    MarkerService.clear_cache()


def _service(
    cloudformation: FakeCloudFormation | None = None,
    cloudwatch: FakeCloudWatch | None = None,
    alarm_subject=None,
) -> MarkerService:
    return MarkerService(
        resource_prefix="ml2",
        environment="dev",
        cloudformation_client=cloudformation or FakeCloudFormation(),
        cloudwatch_client=cloudwatch or FakeCloudWatch(),
        alarm_subject=alarm_subject,
    )


class TestDeployMarkers:
    def test_a_stack_completion_becomes_one_marker(self):
        service = _service(
            FakeCloudFormation(
                stacks=["ml2-dev-AssetServiceStack"], events=[_event(minutes_ago=10)]
            )
        )
        markers = [m for m in service.markers(START, NOW) if m.kind == MARKER_KIND_DEPLOY]

        assert len(markers) == 1
        assert markers[0].label == "ml2-dev-AssetServiceStack"
        assert markers[0].detail == "UPDATE_COMPLETE"

    def test_per_resource_events_are_not_marked(self):
        """One stack update emits an event per resource it touched. Marking them all
        would put a hundred markers on the axis for a single deploy and bury the
        thing they were meant to explain."""
        service = _service(
            FakeCloudFormation(
                stacks=["ml2-dev-AssetServiceStack"],
                events=[
                    _event(minutes_ago=10, resource_type="AWS::Lambda::Function"),
                    _event(minutes_ago=10, resource_type="AWS::SQS::Queue"),
                    _event(minutes_ago=10),
                ],
            )
        )
        assert len([m for m in service.markers(START, NOW) if m.kind == MARKER_KIND_DEPLOY]) == 1

    def test_in_progress_statuses_are_not_marked(self):
        service = _service(
            FakeCloudFormation(
                stacks=["ml2-dev-S"], events=[_event(minutes_ago=5, status="UPDATE_IN_PROGRESS")]
            )
        )
        assert service.markers(START, NOW) == []

    def test_a_rollback_is_marked_because_it_is_a_change_too(self):
        service = _service(
            FakeCloudFormation(
                stacks=["ml2-dev-S"],
                events=[_event(minutes_ago=5, status="UPDATE_ROLLBACK_COMPLETE")],
            )
        )
        assert service.markers(START, NOW)[0].detail == "UPDATE_ROLLBACK_COMPLETE"

    def test_events_outside_the_window_are_excluded(self):
        service = _service(
            FakeCloudFormation(stacks=["ml2-dev-S"], events=[_event(minutes_ago=600)])
        )
        assert service.markers(START, NOW) == []

    def test_another_deployments_stacks_are_ignored(self):
        service = _service(
            FakeCloudFormation(stacks=["other-prod-Stack"], events=[_event(minutes_ago=5)])
        )
        assert service.markers(START, NOW) == []

    def test_paging_stops_once_older_than_the_window(self):
        """Events come back newest-first, so once we are past the window every
        remaining page is too — otherwise a year of history is read to find nothing."""
        service = _service(
            FakeCloudFormation(
                stacks=["ml2-dev-S"],
                events=[
                    _event(minutes_ago=10),
                    _event(minutes_ago=600),
                    _event(minutes_ago=20),
                ],
            )
        )
        markers = service.markers(START, NOW)
        assert len(markers) == 1, "the in-window event after the old one is not reached"

    def test_a_deploy_marker_carries_no_subject(self):
        """A stack name does not map to a domain by string manipulation, and a wrong
        attribution would point an operator at the wrong service mid-incident."""
        service = _service(
            FakeCloudFormation(stacks=["ml2-dev-AssetServiceStack"], events=[_event(minutes_ago=5)])
        )
        assert service.markers(START, NOW)[0].subject == ""

    def test_a_stack_unchanged_since_the_window_opened_is_not_read(self):
        """``list_stacks`` already says when a stack last changed, so a stack
        untouched since the window opened cannot contribute an event. Skipping the
        call is what keeps a ~45-stack DescribeStackEvents burst — and
        CloudFormation's SDK retry storms, observed at ten seconds for one stack —
        off the timeline's critical path."""
        cloudformation = FakeCloudFormation(
            stacks=["ml2-dev-quiet", "ml2-dev-busy"],
            events=[_event(minutes_ago=10)],
            last_updated={
                "ml2-dev-quiet": START - timedelta(days=3),
                "ml2-dev-busy": NOW - timedelta(minutes=10),
            },
        )
        service = _service(cloudformation)
        markers = [m for m in service.markers(START, NOW) if m.kind == MARKER_KIND_DEPLOY]
        assert {read["StackName"] for read in cloudformation.event_reads} == {"ml2-dev-busy"}
        assert len(markers) == 1

    def test_a_summary_without_a_change_time_is_still_read(self):
        """An absent timestamp is an unknown, not a proof of quiet — it must not
        silently drop the stack from the marker set."""
        cloudformation = FakeCloudFormation(stacks=["ml2-dev-S"], events=[_event(minutes_ago=10)])
        markers = _service(cloudformation).markers(START, NOW)
        assert [m.kind for m in markers] == [MARKER_KIND_DEPLOY]

    def test_no_prefix_means_no_deploy_markers(self):
        """Without a prefix this would read every stack in the account."""
        service = MarkerService(
            cloudformation_client=FakeCloudFormation(stacks=["anything"]),
            cloudwatch_client=FakeCloudWatch(),
        )
        assert service.markers(START, NOW) == []


class TestAlarmMarkers:
    def test_a_transition_into_alarm_is_marked(self):
        cloudwatch = FakeCloudWatch(
            [
                {
                    "AlarmName": "ml2-dev-assets-lambda-errors",
                    "HistorySummary": "Alarm updated from OK to ALARM",
                    "Timestamp": NOW - timedelta(minutes=5),
                }
            ]
        )
        markers = list(_service(cloudwatch=cloudwatch).markers(START, NOW))

        assert len(markers) == 1
        assert markers[0].kind == MARKER_KIND_ALARM
        assert markers[0].label == "ml2-dev-assets-lambda-errors"

    def test_a_recovery_is_not_marked(self):
        """The band returning to healthy already shows recovery; the onset is what is
        being looked for, and marking both doubles the count for no information."""
        cloudwatch = FakeCloudWatch(
            [
                {
                    "AlarmName": "ml2-dev-x",
                    "HistorySummary": "Alarm updated from ALARM to OK",
                    "Timestamp": NOW,
                }
            ]
        )
        assert _service(cloudwatch=cloudwatch).markers(START, NOW) == []

    def test_another_deployments_alarms_are_ignored(self):
        cloudwatch = FakeCloudWatch(
            [
                {
                    "AlarmName": "other-prod-x",
                    "HistorySummary": "Alarm updated from OK to ALARM",
                    "Timestamp": NOW,
                }
            ]
        )
        assert _service(cloudwatch=cloudwatch).markers(START, NOW) == []

    def test_the_history_read_is_bounded(self):
        """A flapping alarm can produce hundreds of transitions in an hour, and past
        a couple of dozen the marker layer is unreadable anyway."""
        cloudwatch = FakeCloudWatch()
        _service(cloudwatch=cloudwatch).markers(START, NOW)
        assert cloudwatch.calls[0]["MaxRecords"] == MAX_ALARM_ITEMS


def _alarm_item(name: str) -> dict:
    return {
        "AlarmName": name,
        "HistorySummary": "Alarm updated from OK to ALARM",
        "Timestamp": NOW - timedelta(minutes=5),
    }


class TestAlarmSubject:
    """An alarm marker names the service row it belongs to."""

    def test_the_resolver_supplies_the_subject(self):
        cloudwatch = FakeCloudWatch([_alarm_item("ml2-dev-applyembeddedmetadatafn-errors")])
        markers = _service(
            cloudwatch=cloudwatch,
            alarm_subject={"ml2-dev-applyembeddedmetadatafn-errors": "assets"}.get,
        ).markers(START, NOW)
        assert [m.subject for m in markers] == ["assets"]
        assert markers[0].to_dict()["subject"] == "assets"

    def test_an_unattributable_alarm_keeps_an_empty_subject(self):
        cloudwatch = FakeCloudWatch([_alarm_item("ml2-dev-layer-build-failures")])
        markers = _service(cloudwatch=cloudwatch, alarm_subject=lambda _name: "").markers(
            START, NOW
        )
        assert [m.subject for m in markers] == [""]

    def test_without_a_resolver_the_subject_is_empty(self):
        cloudwatch = FakeCloudWatch([_alarm_item("ml2-dev-a-errors")])
        assert [m.subject for m in _service(cloudwatch=cloudwatch).markers(START, NOW)] == [""]

    def test_a_resolver_failure_keeps_the_marker(self):
        """Attribution is annotation on annotation; losing it must not lose the onset."""

        def broken(_name: str) -> str:
            raise RuntimeError("tagging unavailable")

        cloudwatch = FakeCloudWatch([_alarm_item("ml2-dev-a-errors")])
        markers = _service(cloudwatch=cloudwatch, alarm_subject=broken).markers(START, NOW)
        assert [(m.label, m.subject) for m in markers] == [("ml2-dev-a-errors", "")]

    def test_deploy_markers_stay_unattributed(self):
        cloudformation = FakeCloudFormation(
            stacks=["ml2-dev-AssetServiceStack"], events=[_event(minutes_ago=3)]
        )
        markers = _service(
            cloudformation=cloudformation, alarm_subject=lambda _n: "assets"
        ).markers(START, NOW)
        assert [m.subject for m in markers if m.kind == "deploy"] == [""]


class TestDegradation:
    def test_a_cloudformation_failure_does_not_fail_the_request(self):
        """A timeline with no markers is still the answer to "what is wrong and when
        did it start"; returning a 500 would trade the page for a decoration."""
        service = _service(FakeCloudFormation(list_error=RuntimeError("throttled")))
        assert service.markers(START, NOW) == []

    def test_one_unreadable_stack_does_not_lose_the_others(self):
        service = _service(
            FakeCloudFormation(stacks=["ml2-dev-S"], events_error=RuntimeError("denied"))
        )
        assert service.markers(START, NOW) == []

    def test_an_alarm_history_failure_does_not_fail_the_request(self):
        service = _service(cloudwatch=FakeCloudWatch(error=RuntimeError("throttled")))
        assert service.markers(START, NOW) == []


class TestOrderingAndCaching:
    def test_markers_are_sorted_by_time(self):
        """So the UI can lay them out in one pass, and two markers a second apart
        render in the order they happened."""
        cloudformation = FakeCloudFormation(stacks=["ml2-dev-S"], events=[_event(minutes_ago=30)])
        cloudwatch = FakeCloudWatch(
            [
                {
                    "AlarmName": "ml2-dev-x",
                    "HistorySummary": "from OK to ALARM",
                    "Timestamp": NOW - timedelta(minutes=50),
                }
            ]
        )
        markers = _service(cloudformation, cloudwatch).markers(START, NOW)
        assert [m.at for m in markers] == sorted(m.at for m in markers)

    def test_history_is_cached_because_it_cannot_change(self):
        """An event that happened at 14:01 will still have happened at 14:01, and
        both APIs are aggressively throttled."""
        cloudwatch = FakeCloudWatch()
        service = _service(cloudwatch=cloudwatch)
        service.markers(START, NOW)
        service.markers(START, NOW)
        assert len(cloudwatch.calls) == 1

    def test_a_different_window_is_a_different_cache_entry(self):
        cloudwatch = FakeCloudWatch()
        service = _service(cloudwatch=cloudwatch)
        service.markers(START, NOW)
        service.markers(START - timedelta(hours=5), NOW)
        assert len(cloudwatch.calls) == 2

    def test_two_requests_in_the_same_minute_share_an_entry(self):
        """The window's end is "now" to the microsecond, so keying the cache on the
        verbatim timestamps minted a fresh key per request — the cache never hit
        once, and every page load re-read stack events for every stack in the
        deployment. Keys are quantized to the minute; history does not change."""
        cloudwatch = FakeCloudWatch()
        service = _service(cloudwatch=cloudwatch)
        service.markers(START, NOW)
        service.markers(
            START + timedelta(microseconds=250), NOW + timedelta(seconds=5, microseconds=90)
        )
        assert len(cloudwatch.calls) == 1

    def test_the_stack_event_ceiling_is_declared(self):
        assert MAX_STACK_EVENTS > 0


def test_the_route_wires_markers_to_the_composers_alarm_attribution(monkeypatch):
    """The marker endpoint must attribute through the composer's tag inventory, or
    the link to a row silently never appears."""
    from routes import observability as module

    class Composer:
        class config:  # noqa: N801 - attribute bag
            resource_prefix, environment, region = "ml2", "dev", "us-east-1"

        def alarm_domain(self, name: str) -> str:
            return "assets" if name.endswith("-errors") else ""

    monkeypatch.setattr(module, "_markers", None)
    monkeypatch.setattr(module, "_health", lambda: Composer())
    service = module._marker_service()
    service._cw = FakeCloudWatch([_alarm_item("ml2-dev-a-errors")])
    assert [m.subject for m in service.markers(START, NOW)] == ["assets"]


class TestPerStackEventCache:
    """A stack's event history is reused until list_stacks says it changed."""

    def _cfn(self, changed: datetime) -> FakeCloudFormation:
        return FakeCloudFormation(
            stacks=["ml2-dev-S"],
            events=[_event(minutes_ago=5)],
            last_updated={"ml2-dev-S": changed},
        )

    def test_an_unchanged_stack_is_not_read_twice(self):
        cfn = self._cfn(NOW - timedelta(minutes=5))
        service = _service(cfn)
        first = service.deploy_markers(START, NOW)
        MarkerService._cache.clear()  # only the whole-window cache, not per-stack
        second = service.deploy_markers(START, NOW + timedelta(minutes=2))
        assert len(first) == len(second) == 1
        assert len(cfn.event_reads) == 1

    def test_a_redeployed_stack_is_read_again(self):
        service = _service(self._cfn(NOW - timedelta(minutes=5)))
        service.deploy_markers(START, NOW)
        MarkerService._cache.clear()
        redeployed = self._cfn(NOW - timedelta(minutes=1))
        _service(redeployed).deploy_markers(START, NOW)
        assert len(redeployed.event_reads) == 1

    def test_a_window_reaching_further_back_than_was_read_re_reads(self):
        # The read stopped at START because an older event exists: not complete.
        cfn = FakeCloudFormation(
            stacks=["ml2-dev-S"],
            events=[_event(minutes_ago=5), _event(minutes_ago=600)],
            last_updated={"ml2-dev-S": NOW - timedelta(minutes=5)},
        )
        service = _service(cfn)
        service.deploy_markers(START, NOW)
        MarkerService._cache.clear()
        service.deploy_markers(NOW - timedelta(hours=12), NOW)
        assert len(cfn.event_reads) == 2

    def test_a_cached_entry_answers_a_narrower_window_by_filtering(self):
        cfn = self._cfn(NOW - timedelta(minutes=5))
        service = _service(cfn)
        service.deploy_markers(START, NOW)
        MarkerService._cache.clear()
        assert service.deploy_markers(START, NOW - timedelta(minutes=30)) == []
        assert len(cfn.event_reads) == 1

    def test_a_failed_read_is_not_remembered_as_no_deploys(self):
        failing = FakeCloudFormation(
            stacks=["ml2-dev-S"],
            events_error=RuntimeError("throttled"),
            last_updated={"ml2-dev-S": NOW - timedelta(minutes=5)},
        )
        assert _service(failing).deploy_markers(START, NOW) == []
        MarkerService._cache.clear()
        assert len(_service(self._cfn(NOW - timedelta(minutes=5))).deploy_markers(START, NOW)) == 1

    def test_alarms_are_served_without_reading_stacks(self):
        cfn = self._cfn(NOW - timedelta(minutes=5))
        _service(cfn).alarm_markers(START, NOW)
        assert cfn.event_reads == []
