"""Face-index provisioning wiring in EntityServiceStack.

The properties pinned here are the ones a synth cannot catch on its own:

* **Nothing is synthesized when enrollment is off.** A worker that could create a
  collection in a deployment that stores no biometrics is a grant that cannot be
  exercised — the same rule the API role's IndexFaces grant already follows.
* **The worker's Rekognition grant is CreateCollection + DescribeCollection on the
  tenant namespace only.** No IndexFaces (the attach route's), no delete (the erasure
  worker's), and never the transient pattern.
* **The lifecycle rule subscribes to every status-changing detail type**, not just
  TenantCreated — the projection is what the sweep enumerates.
* **The custom resource carries a code hash**, or CloudFormation never re-invokes it.
* **The seed can only invoke the worker and GET /v1/tenants.**

"""

from __future__ import annotations

import pytest
from aws_cdk.assertions import Match, Template

from constants import IdentityFeatures, Tenants
from tests.stacks.test_entity_service_stack import _actions, _stack_with_faces


@pytest.fixture(scope="module")
def enrolled() -> Template:
    return _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)


@pytest.fixture(scope="module")
def not_enrolled() -> Template:
    return _stack_with_faces(suggestion_enabled=True, enrollment_enabled=False)


def _statements(template: Template) -> list[dict]:
    out: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        statements = policy["Properties"]["PolicyDocument"]["Statement"]
        out.extend(statements if isinstance(statements, list) else [statements])
    return out


def _by_sid(template: Template, sid: str) -> dict | None:
    for statement in _statements(template):
        if statement.get("Sid") == sid:
            return statement
    return None


def _resources_of(statement: dict) -> list:
    resource = statement.get("Resource")
    return resource if isinstance(resource, list) else [resource]


class TestGatedOnBothFlags:
    def test_absent_when_enrollment_is_off(self, not_enrolled: Template):
        assert _by_sid(not_enrolled, "FaceIndexProvisionerCreate") is None
        assert _by_sid(not_enrolled, "FaceIndexSeedListTenants") is None
        rules = not_enrolled.find_resources(
            "AWS::Events::Rule",
            {
                "Properties": {
                    "EventPattern": {"detail-type": Match.array_with([Tenants.TENANT_CREATED])}
                }
            },
        )
        assert rules == {}

    def test_absent_when_faces_are_off(self):
        template = _stack_with_faces(enabled=False)
        assert _by_sid(template, "FaceIndexProvisionerCreate") is None

    def test_present_when_enrollment_is_on(self, enrolled: Template):
        assert _by_sid(enrolled, "FaceIndexProvisionerCreate") is not None


class TestWorkerGrant:
    def test_create_and_describe_only_on_the_tenant_namespace(self, enrolled: Template):
        statement = _by_sid(enrolled, "FaceIndexProvisionerCreate")
        assert statement is not None
        actions = set(_actions(statement))
        assert actions == {"rekognition:CreateCollection", "rekognition:DescribeCollection"}
        for resource in _resources_of(statement):
            rendered = str(resource)
            assert "collection/mlake-dev-t-*" in rendered or "-t-*" in rendered
            assert "transient" not in rendered

    def test_no_index_or_delete(self, enrolled: Template):
        statement = _by_sid(enrolled, "FaceIndexProvisionerCreate")
        actions = _actions(statement)
        assert "rekognition:IndexFaces" not in actions
        assert "rekognition:DeleteCollection" not in actions
        assert "rekognition:DeleteFaces" not in actions


class TestLifecycleRule:
    def test_subscribes_to_every_lifecycle_detail_type(self, enrolled: Template):
        rules = enrolled.find_resources(
            "AWS::Events::Rule",
            {
                "Properties": {
                    "EventPattern": {"detail-type": Match.array_with([Tenants.TENANT_CREATED])}
                }
            },
        )
        assert len(rules) == 1
        pattern = next(iter(rules.values()))["Properties"]["EventPattern"]
        assert set(pattern["detail-type"]) == set(Tenants.LIFECYCLE_DETAIL_TYPES)
        assert "TenantDeletionRequested" not in pattern["detail-type"]

    def test_target_has_retry_and_a_dlq(self, enrolled: Template):
        rules = enrolled.find_resources(
            "AWS::Events::Rule",
            {
                "Properties": {
                    "EventPattern": {"detail-type": Match.array_with([Tenants.TENANT_CREATED])}
                }
            },
        )
        target = next(iter(rules.values()))["Properties"]["Targets"][0]
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == (
            IdentityFeatures.FACE_INDEX_WORKER_RETRY_ATTEMPTS
        )
        assert "DeadLetterConfig" in target


class TestSweep:
    def test_scheduled_at_the_hydration_cadence_with_the_sweep_payload(self, enrolled: Template):
        enrolled.has_resource_properties(
            "AWS::Events::Rule",
            {
                "ScheduleExpression": (
                    f"rate({IdentityFeatures.FACE_INDEX_SWEEP_SCHEDULE_HOURS} hours)"
                ),
                "Targets": Match.array_with(
                    [Match.object_like({"Input": Match.string_like_regexp(r'.*"sweep":\s*true.*')})]
                ),
            },
        )

    def test_gap_alarm_dimensions_on_what_the_worker_writes(self, enrolled: Template):
        enrolled.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {
                "MetricName": IdentityFeatures.FACE_INDEX_SEED_GAP_METRIC,
                "Namespace": IdentityFeatures.FACE_INDEX_METRIC_NAMESPACE,
                "Dimensions": [
                    {"Name": "service", "Value": IdentityFeatures.FACE_INDEX_METRIC_SERVICE}
                ],
                "EvaluationPeriods": 2,
                "Threshold": 0,
            },
        )
        # And the worker publishes under the same namespace + service.
        workers = enrolled.find_resources(
            "AWS::Lambda::Function",
            {
                "Properties": {
                    "Environment": {
                        "Variables": {
                            "POWERTOOLS_METRICS_NAMESPACE": IdentityFeatures.FACE_INDEX_METRIC_NAMESPACE
                        }
                    }
                }
            },
        )
        assert len(workers) == 1
        variables = next(iter(workers.values()))["Properties"]["Environment"]["Variables"]
        assert variables["POWERTOOLS_SERVICE_NAME"] == IdentityFeatures.FACE_INDEX_METRIC_SERVICE
        assert variables["FACES_ENROLLMENT_ENABLED"] == "true"


class TestDeploySeed:
    def test_custom_resource_carries_a_code_hash_and_the_worker_name(self, enrolled: Template):
        resources = enrolled.find_resources(
            "AWS::CloudFormation::CustomResource",
            {"Properties": {"WorkerFunctionName": Match.any_value()}},
        )
        assert len(resources) == 1
        props = next(iter(resources.values()))["Properties"]
        assert isinstance(props["CodeHash"], str) and len(props["CodeHash"]) == 16

    def test_seed_may_only_list_tenants_over_the_api(self, enrolled: Template):
        statement = _by_sid(enrolled, "FaceIndexSeedListTenants")
        assert statement is not None
        assert _actions(statement) == ["execute-api:Invoke"]
        for resource in _resources_of(statement):
            assert "GET/v1/tenants" in str(resource)

    def test_seed_holds_no_rekognition_or_table_grant(self, enrolled: Template):
        """The seed DRIVES the worker; it creates nothing itself."""
        seed_roles = enrolled.find_resources(
            "AWS::IAM::Policy",
            {
                "Properties": {
                    "PolicyDocument": {
                        "Statement": Match.array_with(
                            [Match.object_like({"Sid": "FaceIndexSeedListTenants"})]
                        )
                    }
                }
            },
        )
        assert len(seed_roles) == 1
        statements = next(iter(seed_roles.values()))["Properties"]["PolicyDocument"]["Statement"]
        for statement in statements:
            for action in _actions(statement):
                assert not action.startswith("rekognition:")
                assert not action.startswith("dynamodb:")


class TestIndexErasureTriggers:
    """Two events route into the erasure worker, not the API."""

    def _rules_for(self, template: Template, detail_type: str) -> dict:
        return template.find_resources(
            "AWS::Events::Rule",
            {"Properties": {"EventPattern": {"detail-type": [detail_type]}}},
        )

    def test_face_index_erasure_requested_reaches_the_erasure_worker_with_a_dlq(self, enrolled):
        rules = self._rules_for(enrolled, "FaceIndexErasureRequested")
        assert len(rules) == 1
        rule = next(iter(rules.values()))["Properties"]
        assert rule["EventPattern"]["source"] == ["media-lake.entities"]
        target = rule["Targets"][0]
        assert "DeadLetterConfig" in target
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2

    def test_tenant_deletion_requested_reaches_the_erasure_worker(self, enrolled):
        rules = self._rules_for(enrolled, Tenants.TENANT_DELETION_REQUESTED)
        assert len(rules) == 1
        rule = next(iter(rules.values()))["Properties"]
        assert rule["EventPattern"]["source"] == [Tenants.EVENT_SOURCE]

    def test_both_rules_exist_even_with_enrollment_off(self, not_enrolled):
        """Turning storage off must not prevent removing what was stored."""
        assert len(self._rules_for(not_enrolled, "FaceIndexErasureRequested")) == 1
        assert len(self._rules_for(not_enrolled, Tenants.TENANT_DELETION_REQUESTED)) == 1

    def test_the_erasure_worker_may_reinvoke_only_itself(self, enrolled):
        statement = _by_sid(enrolled, "ErasureReinvokeSelf")
        assert statement is not None
        assert _actions(statement) == ["lambda:InvokeFunction"]
        for resource in _resources_of(statement):
            assert "identityerasurefn" in str(resource)
