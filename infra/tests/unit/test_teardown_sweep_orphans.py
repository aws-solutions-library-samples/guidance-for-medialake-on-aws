"""scripts/teardown-sweep-orphans.py: the state machine, Scheduler and EventsV2 sweeps.

Each test drives a sweep against a fake boto3 session that serves canned list pages
and records every mutating call, so it checks what would be deleted, in what order,
and that a dry run deletes nothing.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "teardown-sweep-orphans.py"
_spec = importlib.util.spec_from_file_location("teardown_sweep_orphans", _SCRIPT)
sweep = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep)

TOKEN = "m2-dev-"


class _Paginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **kwargs):
        pages = self._pages(**kwargs) if callable(self._pages) else self._pages
        return iter(pages)


class _Client:
    """Serves ``pages[operation]`` and records every other call as (name, kwargs)."""

    def __init__(self, pages: dict[str, Any]):
        self._pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get_paginator(self, operation):
        return _Paginator(self._pages[operation])

    def __getattr__(self, name):
        def call(**kwargs):
            self.calls.append((name, kwargs))
            return {}

        return call


class _Session:
    def __init__(self, **clients):
        self._clients = clients

    def client(self, service):
        return self._clients[service]


def _sfn():
    machines = [
        {"name": "m2-dev-pipeline-a", "stateMachineArn": "arn:sm:a"},
        {"name": "m2-dev-pipeline-b", "stateMachineArn": "arn:sm:b"},
        {"name": "other-env-pipeline", "stateMachineArn": "arn:sm:x"},
    ]
    running = {"arn:sm:a": [{"executionArn": "arn:ex:a1"}], "arn:sm:b": []}
    return _Client(
        {
            "list_state_machines": [{"stateMachines": machines}],
            "list_executions": lambda stateMachineArn, statusFilter: [
                {"executions": running[stateMachineArn] if statusFilter == "RUNNING" else []}
            ],
        }
    )


def test_state_machines_stop_running_executions_before_delete():
    client = _sfn()
    failures: list[str] = []
    assert sweep.sweep_state_machines(_Session(stepfunctions=client), TOKEN, True, failures) == 2
    assert client.calls == [
        (
            "stop_execution",
            {
                "executionArn": "arn:ex:a1",
                "error": "Teardown",
                "cause": "teardown-sweep-orphans.py",
            },
        ),
        ("delete_state_machine", {"stateMachineArn": "arn:sm:a"}),
        ("delete_state_machine", {"stateMachineArn": "arn:sm:b"}),
    ]
    assert not failures


def test_state_machine_dry_run_changes_nothing():
    client = _sfn()
    assert sweep.sweep_state_machines(_Session(stepfunctions=client), TOKEN, False, []) == 2
    assert client.calls == []


def _scheduler():
    return _Client(
        {
            "list_schedule_groups": [
                {"ScheduleGroups": [{"Name": "default"}, {"Name": "m2-dev-pipelines"}]}
            ],
            "list_schedules": lambda NamePrefix: [
                {
                    "Schedules": [
                        {"GroupName": "m2-dev-pipelines", "Name": "m2-dev-pipe-rule-x-0"},
                        {"GroupName": "default", "Name": "m2-dev-reviews-sla"},
                    ]
                }
            ],
        }
    )


def test_schedules_delete_the_group_and_loose_schedules_once():
    client = _scheduler()
    assert sweep.sweep_schedules(_Session(scheduler=client), TOKEN, True, []) == 2
    # The grouped schedule goes with its group; only the loose one is deleted alone.
    assert client.calls == [
        ("delete_schedule_group", {"Name": "m2-dev-pipelines"}),
        ("delete_schedule", {"GroupName": "default", "Name": "m2-dev-reviews-sla"}),
    ]


def _eventsv2():
    bus = "arn:aws:events:us-east-1:1:event-busv2/m2-dev-events/abc"
    return _Client(
        {
            "list_event_buses": lambda NamePrefix: [
                {"EventBuses": [{"Name": "m2-dev-events", "EventBusArn": bus}]}
            ],
            "list_subscribers": lambda EventBusArn: [
                {
                    "Subscribers": [
                        {
                            "SubscriberArn": "arn:aws:events:us-east-1:1:subscriber/m2-dev-pipe-rule-x/id1"
                        }
                    ]
                }
            ],
            "list_event_sources": lambda EventBusArn: [
                {
                    "EventSources": [
                        {"EventSourceArn": "arn:aws:events:us-east-1:1:event-source/m2-dev-s3/id2"}
                    ]
                }
            ],
        }
    )


@pytest.mark.parametrize("data_plane_live", [True, False])
def test_eventsv2_clears_the_bus_and_deletes_it_only_after_data_plane(data_plane_live):
    client = _eventsv2()
    count = sweep.sweep_eventsv2(_Session(eventbridgev2=client), TOKEN, data_plane_live, True, [])
    names = [name for name, _ in client.calls]
    assert names[:2] == ["delete_subscriber", "delete_event_source"]
    assert ("delete_event_bus" in names) is (not data_plane_live)
    assert count == (2 if data_plane_live else 3)


def test_eventsv2_dry_run_counts_without_deleting():
    client = _eventsv2()
    assert sweep.sweep_eventsv2(_Session(eventbridgev2=client), TOKEN, False, False, []) == 3
    assert client.calls == []


def test_verify_lists_the_new_categories():
    assert {"eventsv2 buses", "scheduler schedules", "state machines"} <= set(
        sweep.VERIFY_CATEGORIES
    )


def _logs(names):
    return _Client({"describe_log_groups": [{"logGroups": [{"logGroupName": n} for n in names]}]})


_LOG_GROUPS = [
    "/aws/lambda/m2-dev-assets-api",
    "/aws/apigateway/m2-dev-notifications-ws-access",
    # AgentCore runtime names forbid hyphens, so their log groups use underscores.
    "/aws/bedrock-agentcore/runtimes/m2_dev_interface_agent-AbC123-DEFAULT",
    # The REST API access log group puts the environment AFTER "access-logs".
    "/aws/apigateway/m2-access-logs-dev",
    "/aws/lambda/m2-prod-assets-api",
    "/aws/apigateway/m2-access-logs-prod",
    "/aws/bedrock-agentcore/runtimes/m2_prod_interface_agent-XyZ-DEFAULT",
]


def test_log_groups_match_the_hyphen_underscore_and_access_log_forms():
    client = _logs(_LOG_GROUPS)
    failures: list[str] = []
    assert sweep.sweep_log_groups(_Session(logs=client), "m2", "dev", True, failures) == 4
    assert failures == []
    assert [c[1]["logGroupName"] for c in client.calls] == [
        "/aws/lambda/m2-dev-assets-api",
        "/aws/apigateway/m2-dev-notifications-ws-access",
        "/aws/bedrock-agentcore/runtimes/m2_dev_interface_agent-AbC123-DEFAULT",
        "/aws/apigateway/m2-access-logs-dev",
    ]


def test_access_log_group_is_kept_while_the_api_stage_exists():
    """API Gateway re-creates its access log group until the stage is gone."""
    client = _logs(_LOG_GROUPS)
    deleted = sweep.sweep_log_groups(
        _Session(logs=client), "m2", "dev", True, [], api_stage_live=True
    )
    assert deleted == 3
    assert "/aws/apigateway/m2-access-logs-dev" not in [c[1]["logGroupName"] for c in client.calls]


def test_log_group_dry_run_counts_without_deleting():
    client = _logs(_LOG_GROUPS)
    assert sweep.sweep_log_groups(_Session(logs=client), "m2", "dev", False, []) == 4
    assert client.calls == []
