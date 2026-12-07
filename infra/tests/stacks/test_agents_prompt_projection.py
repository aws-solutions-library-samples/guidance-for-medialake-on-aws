"""Agents stack: the prompts subscription and the prompts read at publish.

Since 2026-11-10 the agents event consumers are buffered (Durable Event
Handoff): rule -> managed queue -> Lambda with partial-batch reporting, in the
nested AgentsEventSubscriptionsStack, so the agents stack stays under 500.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from tests._consumer_routes import consumer_template

from .test_agents_fabric_workers import _actions, _fn_logical_id
from .test_agents_service_hardening import (
    _REPO_ROOT,
    ENVIRONMENT,
    PREFIX,
    _absolute_from_asset,
)

FN = "agents-prompt-projection"


@pytest.fixture(scope="module")
def templates() -> tuple[Template, Template]:
    from constructs.domain.agents_fabric_workers import AgentsEventSubscriptionsStack
    from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
    from stacks.core_stack import CoreStack, CoreStackProps

    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                ),
                env=env,
            )
            (nested,) = [
                c for c in stack.node.find_all() if isinstance(c, AgentsEventSubscriptionsStack)
            ]
            # Consumers are EventsV2 subscribers; the view shows each as a classic rule.
            return (
                consumer_template(Template.from_stack(stack)),
                consumer_template(Template.from_stack(nested)),
            )
    finally:
        os.chdir(previous)


@pytest.fixture(scope="module")
def template(templates) -> Template:
    return templates[0]


def _queue_name(nested: Template, queue_logical_id: str) -> str:
    return nested.find_resources("AWS::SQS::Queue")[queue_logical_id]["Properties"]["QueueName"]


@pytest.mark.parametrize(
    ("pattern_source", "detail_types", "queue"),
    [
        (
            "media-lake.prompts",
            [
                "PromptArchived",
                "PromptRestored",
                "PromptVersionDeprecated",
                "PromptVersionPublished",
            ],
            f"{PREFIX}-{ENVIRONMENT}-agents-prompt-events",
        ),
        (
            "media-lake.tenants",
            ["TenantDeletionRequested"],
            f"{PREFIX}-{ENVIRONMENT}-agents-tenant-deletion-events",
        ),
    ],
)
def test_the_event_consumers_are_buffered(templates, pattern_source, detail_types, queue) -> None:
    _parent, nested = templates
    rules = [
        r["Properties"]
        for r in nested.find_resources("AWS::Events::Rule").values()
        if r["Properties"]["EventPattern"]["source"] == [pattern_source]
    ]
    (rule,) = rules
    assert sorted(rule["EventPattern"]["detail-type"]) == detail_types
    (target,) = rule["Targets"]
    # The rule targets the queue (not the Lambda), with its own dead-letter config.
    queue_ids = [
        lid for lid in nested.find_resources("AWS::SQS::Queue") if lid in json.dumps(target["Arn"])
    ]
    assert len(queue_ids) == 1 and _queue_name(nested, queue_ids[0]) == queue
    assert "DeadLetterConfig" in target


def test_the_projection_reads_its_queue_with_partial_batch_reports(template) -> None:
    lid = _fn_logical_id(template, FN)
    mappings = [
        m["Properties"]
        for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if lid in json.dumps(m["Properties"].get("FunctionName"))
    ]
    assert len(mappings) == 1
    assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


def test_no_agents_event_consumer_is_a_direct_lambda_target(template) -> None:
    for name in (FN, "agents-tenant-deprovision"):
        lid = _fn_logical_id(template, name)
        for r in template.find_resources("AWS::Events::Rule").values():
            assert lid not in json.dumps(r["Properties"].get("Targets", [])), name


def test_the_api_reads_only_prompt_versions(template) -> None:
    stmts = [
        st
        for p in template.find_resources("AWS::IAM::Policy").values()
        for st in p["Properties"]["PolicyDocument"]["Statement"]
        if st.get("Sid") == "ReadPromptVersions"
    ]
    (stmt,) = stmts
    assert _actions(stmt) == ["execute-api:Invoke"]
    resource = json.dumps(stmt["Resource"])
    assert "/v1/GET/prompts/*/versions/*" in resource
    assert "POST" not in resource and "compile" not in resource
