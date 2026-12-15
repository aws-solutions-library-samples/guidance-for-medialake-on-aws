"""A tenant-erasure worker that fails after its retries must leave a message in an alarmed DLQ.

The four domains below take ``TenantDeletionRequested`` (and, for audit, the acks) as a direct
EventBridge → Lambda target. The rule target's dead-letter queue catches only a failure to
DELIVER the event. Once Lambda accepts it, a function error is retried by Lambda's own async
queue and then dropped unless the function has an on-failure destination. A tenant erasure
that raised (an OpenSearch 403, a throttled delete) therefore vanished: no ack, no
verification, no DLQ message, no alarm. The users and entities workers already had the
destination; these four did not.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from tests.stacks import test_audit_service_stack as audit_tests
from tests.stacks import test_pipelines_service_stack as pipelines_tests
from tests.stacks import test_teams_service_stack as teams_tests
from tests.stacks import test_templates_service_stack as templates_tests


def _teams_template() -> Template:
    app, env = App(), Environment(account="123456789012", region="us-east-1")
    return Template.from_stack(teams_tests._create_stack(app, env))


def _templates_template() -> Template:
    app, env = App(), Environment(account="123456789012", region="us-east-1")
    return templates_tests._template(app, env)


#: (id, template factory, fragment of the erasure function's logical id)
_WORKERS = [
    ("audit", audit_tests._create_stack, "AuditDeprovisionFn"),
    ("teams", _teams_template, "TeamsDeprovisionTenantWorkerFn"),
    ("templates", _templates_template, "TemplatesDeprovisionTenant"),
    ("pipelines", pipelines_tests._create_stack, "PipelineStateErasure"),
]


@pytest.fixture(scope="module", params=_WORKERS, ids=[w[0] for w in _WORKERS])
def worker(request):
    _, factory, fragment = request.param
    return factory(), fragment


def _queue_ids(template: Template) -> dict:
    return template.find_resources("AWS::SQS::Queue")


def test_a_failed_erasure_lands_in_a_dlq(worker):
    template, fragment = worker
    configs = {
        logical: res["Properties"]
        for logical, res in template.find_resources("AWS::Lambda::EventInvokeConfig").items()
        if fragment in logical
    }
    assert len(configs) == 1, list(configs)
    (props,) = configs.values()
    assert props["MaximumRetryAttempts"] == 2
    destination = props["DestinationConfig"]["OnFailure"]["Destination"]
    queue_id = destination["Fn::GetAtt"][0]
    queue = _queue_ids(template)[queue_id]
    assert queue["Properties"]["QueueName"].endswith("-dlq")


def test_that_dlq_has_a_depth_alarm(worker):
    template, fragment = worker
    (config,) = (
        res["Properties"]
        for logical, res in template.find_resources("AWS::Lambda::EventInvokeConfig").items()
        if fragment in logical
    )
    queue_id = config["DestinationConfig"]["OnFailure"]["Destination"]["Fn::GetAtt"][0]
    queue_name = _queue_ids(template)[queue_id]["Properties"]["QueueName"]
    alarmed = [
        res["Properties"]
        for res in template.find_resources("AWS::CloudWatch::Alarm").values()
        if queue_name in str(res["Properties"].get("Dimensions", ""))
        or queue_id in str(res["Properties"].get("Dimensions", ""))
    ]
    assert alarmed, f"no alarm watches {queue_name}"
