"""ConnectorServiceStack: the consumer that shows 'reconnect' on connectors whose
integration lost its OAuth authorization, and clears it on the next sign-in."""

import json
import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.connector_service_stack import ConnectorServiceStack, ConnectorServiceStackProps

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")


@pytest.fixture(scope="module")
def template():
    app = App(context={"environment": "dev"})
    stack = ConnectorServiceStack(
        app,
        "TestConnectorIntegrationAuthStack",
        props=ConnectorServiceStackProps(
            environment="dev", event_bus_name="test-events", resource_prefix="ml2"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _function(template):
    (match,) = [
        (lid, f)
        for lid, f in template.find_resources("AWS::Lambda::Function").items()
        if "connector-integration-authorization" in str(f["Properties"].get("FunctionName", ""))
    ]
    return match


def _patterns(template):
    """Event patterns of the integrations subscriptions: classic rules or EventsV2 subscribers."""
    found = [
        r["Properties"]["EventPattern"]
        for r in template.find_resources("AWS::Events::Rule").values()
        if "EventPattern" in r["Properties"]
    ]
    for sub in template.find_resources("AWS::EventsV2::Subscriber").values():
        for f in sub["Properties"]["FilterConfiguration"]["Filters"]:
            found.append(json.loads(f["Pattern"]))
    return [p for p in found if "media-lake.integrations" in json.dumps(p)]


class TestIntegrationAuthorizationConsumer:
    def test_the_function_knows_the_connectors_table_and_the_bus(self, template):
        _, fn = _function(template)
        env = fn["Properties"]["Environment"]["Variables"]
        assert "CONNECTORS_TABLE" in env
        assert env["EVENT_BUS_NAME"] == "test-events"

    def test_lost_and_sign_in_events_reach_it_through_a_queue(self, template):
        (pattern,) = _patterns(template)
        assert pattern == {
            "source": ["media-lake.integrations"],
            "detail-type": ["IntegrationAuthorizationLost", "CredentialRotated"],
            "detail": {"reason": ["invalid_grant", "token_storage_failed", "oauth_sign_in"]},
        }

    def test_the_function_reads_the_queue_with_partial_batch_reporting(self, template):
        lid, _ = _function(template)
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if json.dumps(m["Properties"]["FunctionName"]).find(lid) >= 0
        ]
        assert len(mappings) == 1
        assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_may_publish_to_this_installs_bus_only(self, template):
        lid, _ = _function(template)
        role = template.find_resources("AWS::Lambda::Function")[lid]["Properties"]["Role"][
            "Fn::GetAtt"
        ][0]
        put = [
            st
            for pol in template.find_resources("AWS::IAM::Policy").values()
            if any(r.get("Ref") == role for r in pol["Properties"]["Roles"])
            for st in pol["Properties"]["PolicyDocument"]["Statement"]
            if "events:PutEvents"
            in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
        ]
        assert put
        assert all("event-bus/test-events" in json.dumps(st["Resource"]) for st in put)
