"""Tests for resource_sweeper — ordered, idempotent runtime resource deletion.

Uses moto for AWS mocking where supported and stub clients for ordering
and idempotency assertions.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from shared_utilities.resource_sweeper import (
    SWEEP_STATUS_ABSENT_UNVERIFIED,
    ResourceDeleter,
    ResourceProbe,
    SweepResult,
    scan_runtime_resources,
    sweep_items,
    sweep_tables,
    verify_tables,
)
from shared_utilities.runtime_registry import (
    ResourceType,
    RuntimeResourceRegistry,
    is_keep_only,
)


def _create_table(table_name: str = "svc-table"):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _item(resource_type, physical_id, deletion_order, **extra):
    base = {
        "PK": "TENANT#t-1",
        "SK": f"RESOURCE#svc#{resource_type}#{physical_id}",
        "resource_type": resource_type,
        "physical_id": physical_id,
        "deletion_order": deletion_order,
    }
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


class TestDeletionOrdering:
    def test_items_deleted_in_ascending_order(self):
        order_seen: list[str] = []
        deleter = MagicMock(spec=ResourceDeleter)
        deleter.delete.side_effect = lambda item: order_seen.append(item["physical_id"])

        items = [
            _item("iam_role", "role", 70),
            _item("lambda", "fn", 20),
            _item("event_source_mapping", "esm", 10),
            _item("sqs_queue", "q", 40),
        ]
        sweep_items(items, deleter=deleter)
        assert order_seen == ["esm", "fn", "q", "role"]

    def test_falls_back_to_resource_type_when_order_missing(self):
        order_seen: list[str] = []
        deleter = MagicMock(spec=ResourceDeleter)
        deleter.delete.side_effect = lambda item: order_seen.append(item["physical_id"])

        # No deletion_order attribute → rank derived from resource_type.
        items = [
            {"PK": "p", "SK": "s1", "resource_type": "iam_role", "physical_id": "role"},
            {"PK": "p", "SK": "s2", "resource_type": "lambda", "physical_id": "fn"},
        ]
        sweep_items(items, deleter=deleter)
        assert order_seen == ["fn", "role"]


# ---------------------------------------------------------------------------
# Idempotency / best-effort
# ---------------------------------------------------------------------------


class TestBestEffort:
    def test_failure_does_not_stop_processing(self):
        deleter = MagicMock(spec=ResourceDeleter)

        def _delete(item):
            if item["physical_id"] == "boom":
                raise RuntimeError("kaboom")
            return True  # True = the delete API accepted it (see SweepResult)

        deleter.delete.side_effect = _delete
        items = [
            _item("lambda", "fn-1", 20),
            _item("lambda", "boom", 20),
            _item("lambda", "fn-2", 20),
        ]
        result = sweep_items(items, deleter=deleter)
        assert result.deleted_count == 2
        assert result.failed_count == 1
        assert result.status == "partial_failure"
        assert result.failed[0]["physical_id"] == "boom"

    def test_protected_resources_skipped(self):
        deleted: list[str] = []
        deleter = MagicMock(spec=ResourceDeleter)

        def _delete(item):
            deleted.append(item["physical_id"])
            return True

        deleter.delete.side_effect = _delete
        items = [
            _item("lambda", "sweeper-self", 20),
            _item("lambda", "fn-2", 20),
        ]
        result = sweep_items(items, deleter=deleter, protected={"sweeper-self"})
        assert deleted == ["fn-2"]
        assert result.deleted_count == 1

    def test_all_success_status(self):
        deleter = MagicMock(spec=ResourceDeleter)
        result = sweep_items([_item("lambda", "fn", 20)], deleter=deleter)
        assert result.status == "success"


# ---------------------------------------------------------------------------
# ResourceDeleter idempotency against moto
# ---------------------------------------------------------------------------


@mock_aws
class TestResourceDeleterIdempotent:
    def test_delete_missing_lambda_is_noop(self):
        deleter = ResourceDeleter(region="us-east-1")
        # No such function — should not raise.
        deleter.delete(_item("lambda", "missing-fn", 20))

    def test_delete_missing_sqs_is_noop(self):
        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(_item("sqs_queue", "missing-q", 40))

    def test_delete_missing_state_machine_is_noop(self):
        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(
            _item(
                "state_machine",
                "arn:aws:states:us-east-1:123456789012:stateMachine:missing",
                50,
            )
        )

    def test_delete_missing_alarm_is_noop(self):
        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(_item("cloudwatch_alarm", "missing-alarm", 55))

    def test_unknown_resource_type_raises(self):
        deleter = ResourceDeleter(region="us-east-1")
        with pytest.raises(ValueError, match="Unknown resource_type"):
            deleter.delete(_item("not_a_type", "x", 99))


@mock_aws
class TestIamRoleDeletion:
    def test_clears_boundary_detaches_and_deletes(self):
        iam = boto3.client("iam", region_name="us-east-1")
        valid_doc = (
            '{"Version":"2012-10-17","Statement":'
            '[{"Effect":"Allow","Action":"s3:GetObject","Resource":"*"}]}'
        )
        assume_doc = (
            '{"Version":"2012-10-17","Statement":'
            '[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},'
            '"Action":"sts:AssumeRole"}]}'
        )
        # Boundary policy + role with the boundary attached.
        boundary = iam.create_policy(
            PolicyName="ml2-dev-pipeline-perms-boundary",
            PolicyDocument=valid_doc,
        )["Policy"]["Arn"]
        iam.create_role(
            RoleName="ml2-dev-pipe-role-abc",
            AssumeRolePolicyDocument=assume_doc,
            PermissionsBoundary=boundary,
        )
        iam.put_role_policy(
            RoleName="ml2-dev-pipe-role-abc",
            PolicyName="inline",
            PolicyDocument=valid_doc,
        )

        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(
            _item(
                "iam_role",
                "ml2-dev-pipe-role-abc",
                70,
                arn="arn:aws:iam::123456789012:role/ml2-dev-pipe-role-abc",
                permissions_boundary_arn=boundary,
            )
        )

        with pytest.raises(ClientError) as exc:
            iam.get_role(RoleName="ml2-dev-pipe-role-abc")
        assert exc.value.response["Error"]["Code"] == "NoSuchEntity"

        # Boundary policy now has zero usage and can be deleted.
        iam.delete_policy(PolicyArn=boundary)

    def test_delete_missing_role_is_noop(self):
        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(_item("iam_role", "no-such-role", 70))


# ---------------------------------------------------------------------------
# Table enumeration + sweep_tables
# ---------------------------------------------------------------------------


@mock_aws
class TestScanAndSweepTables:
    def test_scan_only_returns_resource_items(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="svc",
            resource_type=ResourceType.LAMBDA,
            physical_id="fn-1",
        )
        # A non-resource item that must be ignored.
        table.put_item(Item={"PK": "TENANT#t-1", "SK": "META#entity-1", "data": "x"})

        items = scan_runtime_resources(table)
        assert len(items) == 1
        assert items[0]["physical_id"] == "fn-1"

    def test_sweep_tables_skips_missing_table(self):
        # No tables created — should not raise, returns empty.
        result = sweep_tables(["nonexistent-table"], region="us-east-1")
        assert isinstance(result, SweepResult)
        assert result.deleted_count == 0
        # Reported, so a sweep list that names an undeployed table is visible.
        assert result.missing_tables == ["nonexistent-table"]
        assert result.to_dict()["missing_tables"] == ["nonexistent-table"]
        assert result.scanned_tables == []

    def test_sweep_tables_keeps_an_absent_row_as_evidence(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="svc",
            resource_type=ResourceType.LAMBDA,
            physical_id="missing-fn",
        )
        # The Lambda does not exist in moto, so this is the ALREADY-ABSENT case,
        # NOT a deletion — the distinction this split exists to make. The row is
        # KEPT and marked: for a resource the registry says was created,
        # "not found" most likely means the recorded identifier is wrong and the
        # real resource is still live. Deleting the row destroyed the only
        # evidence of that leak; only a confirmed deletion clears it.
        result = sweep_tables(["svc-table"], region="us-east-1")
        assert result.deleted_count == 0
        assert result.already_absent_count == 1
        assert result.already_absent[0]["physical_id"] == "missing-fn"
        assert result.status == "success"  # absent is not a failure
        assert "svc-table" in result.scanned_tables
        resp = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESOURCE#svc#lambda#missing-fn"})
        assert resp["Item"]["sweep_status"] == SWEEP_STATUS_ABSENT_UNVERIFIED
        assert resp["Item"]["sweep_checked_at"]

    def test_sweep_items_clears_the_row_only_after_a_confirmed_deletion(self):
        """Delete accepted → row cleared; not found → row kept and marked."""
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        for pid in ("real-rule", "wrong-id-rule"):
            registry.register(
                tenant_id="t-1",
                service="svc",
                resource_type=ResourceType.EVENTBRIDGE_RULE,
                physical_id=pid,
            )
        items = table.scan()["Items"]

        class _Deleter:
            def delete(self, item):
                return item["physical_id"] == "real-rule"

        result = sweep_items(items, deleter=_Deleter(), registry_table=table)

        assert result.deleted_count == 1
        assert result.already_absent_count == 1
        remaining = {i["physical_id"]: i for i in table.scan()["Items"]}
        assert "real-rule" not in remaining
        assert remaining["wrong-id-rule"]["sweep_status"] == SWEEP_STATUS_ABSENT_UNVERIFIED


class TestLogGroupDeletion:
    def test_deletes_log_group_by_name(self):
        logs = MagicMock()
        deleter = ResourceDeleter(clients={"logs": logs})
        deleter.delete(_item("log_group", "/aws/lambda/mlake-dev-fn", 15))
        logs.delete_log_group.assert_called_once_with(logGroupName="/aws/lambda/mlake-dev-fn")

    def test_missing_log_group_is_ignored(self):
        logs = MagicMock()
        logs.delete_log_group.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "DeleteLogGroup"
        )
        deleter = ResourceDeleter(clients={"logs": logs})
        # Must not raise.
        deleter.delete(_item("log_group", "/aws/lambda/gone", 15))

    def test_unexpected_error_propagates(self):
        logs = MagicMock()
        logs.delete_log_group.side_effect = ClientError(
            {"Error": {"Code": "OperationAbortedException"}}, "DeleteLogGroup"
        )
        deleter = ResourceDeleter(clients={"logs": logs})
        with pytest.raises(ClientError):
            deleter.delete(_item("log_group", "/aws/lambda/busy", 15))


class TestEventBridgeRuleDeletion:
    """The rule must be deleted on the bus it actually lives on.

    Every one of these is a regression guard for the same production bug: the
    pipelines producer recorded a custom-bus rule as ``physical_id="{bus}/{rule}"``
    with no bus recorded anywhere, so the sweeper asked the DEFAULT bus to delete
    a name that cannot exist there, got ResourceNotFoundException, and counted the
    rule as already gone. The rules then survived every teardown.
    """

    @staticmethod
    def _deleter():
        events = MagicMock()
        events.get_paginator.return_value.paginate.return_value = [{"Targets": [{"Id": "t1"}]}]
        return events, ResourceDeleter(clients={"events": events})

    def test_bus_from_extra_is_used(self):
        events, deleter = self._deleter()
        deleter.delete(
            _item(
                "eventbridge_rule",
                "ml2-dev-pipe-abc-0",
                30,
                extra={"event_bus_name": "ml2-dev-events"},
            )
        )
        events.remove_targets.assert_called_once_with(
            Rule="ml2-dev-pipe-abc-0", Ids=["t1"], EventBusName="ml2-dev-events"
        )
        events.delete_rule.assert_called_once_with(
            Name="ml2-dev-pipe-abc-0", EventBusName="ml2-dev-events"
        )

    def test_bus_derived_from_custom_bus_arn(self):
        events, deleter = self._deleter()
        deleter.delete(
            _item(
                "eventbridge_rule",
                "ml2-dev-pipe-abc-0",
                30,
                arn="arn:aws:events:us-east-1:123:rule/ml2-dev-events/ml2-dev-pipe-abc-0",
            )
        )
        events.delete_rule.assert_called_once_with(
            Name="ml2-dev-pipe-abc-0", EventBusName="ml2-dev-events"
        )

    def test_legacy_bus_slash_rule_physical_id_is_recovered(self):
        """The exact shape already sitting in every deployed environment."""
        events, deleter = self._deleter()
        deleter.delete(_item("eventbridge_rule", "ml2-dev-events/ml2-dev-pipe-abc-0", 30))
        events.delete_rule.assert_called_once_with(
            Name="ml2-dev-pipe-abc-0", EventBusName="ml2-dev-events"
        )

    def test_default_bus_rule_still_deleted_on_default(self):
        events, deleter = self._deleter()
        deleter.delete(
            _item(
                "eventbridge_rule",
                "ml2-dev-connector-abc",
                30,
                arn="arn:aws:events:us-east-1:123:rule/ml2-dev-connector-abc",
            )
        )
        events.delete_rule.assert_called_once_with(
            Name="ml2-dev-connector-abc", EventBusName="default"
        )


class TestIamPolicyDeletion:
    """Order is the whole contract: detach, clear boundaries, versions, delete."""

    @staticmethod
    def _iam(entities=None, versions=None):
        iam = MagicMock()

        def paginator(op):
            p = MagicMock()
            if op == "list_entities_for_policy":
                p.paginate.side_effect = lambda **kw: [
                    entities
                    or {
                        "PolicyRoles": [{"RoleName": "r1"}],
                        "PolicyUsers": [{"UserName": "u1"}],
                        "PolicyGroups": [{"GroupName": "g1"}],
                    }
                ]
            elif op == "list_policy_versions":
                p.paginate.side_effect = lambda **kw: [
                    versions
                    or {
                        "Versions": [
                            {"VersionId": "v1", "IsDefaultVersion": False},
                            {"VersionId": "v2", "IsDefaultVersion": True},
                        ]
                    }
                ]
            else:
                p.paginate.side_effect = lambda **kw: [{}]
            return p

        iam.get_paginator.side_effect = paginator
        return iam

    def _item(self, **extra):
        return _item(
            "iam_policy",
            "ml2-dev-pipe-boundary",
            80,
            arn="arn:aws:iam::123:policy/ml2-dev-pipe-boundary",
            **extra,
        )

    def test_detaches_every_entity_before_deleting(self):
        iam = self._iam()
        calls = []
        for op in (
            "detach_role_policy",
            "detach_user_policy",
            "detach_group_policy",
            "delete_policy_version",
            "delete_policy",
        ):
            getattr(iam, op).side_effect = lambda _op=op, **kw: calls.append(_op)
        ResourceDeleter(clients={"iam": iam}).delete(self._item())
        assert calls.index("detach_role_policy") < calls.index("delete_policy")
        assert calls.index("detach_user_policy") < calls.index("delete_policy")
        assert calls.index("detach_group_policy") < calls.index("delete_policy")
        assert calls.index("delete_policy_version") < calls.index("delete_policy")
        assert calls[-1] == "delete_policy"

    def test_only_non_default_versions_are_deleted(self):
        iam = self._iam()
        ResourceDeleter(clients={"iam": iam}).delete(self._item())
        deleted = [c.kwargs["VersionId"] for c in iam.delete_policy_version.call_args_list]
        assert deleted == ["v1"]

    def test_clears_permissions_boundaries_named_in_extra(self):
        """ListEntitiesForPolicy does NOT report boundary usage, so it is passed in."""
        iam = self._iam(entities={"PolicyRoles": [], "PolicyUsers": [], "PolicyGroups": []})
        arn = "arn:aws:iam::123:policy/ml2-dev-pipe-boundary"
        iam.get_role.return_value = {
            "Role": {"PermissionsBoundary": {"PermissionsBoundaryArn": arn}}
        }
        iam.get_user.return_value = {
            "User": {"PermissionsBoundary": {"PermissionsBoundaryArn": arn}}
        }
        ResourceDeleter(clients={"iam": iam}).delete(
            self._item(
                extra={
                    "boundary_role_names": ["ml2-dev-pipe-role-abc"],
                    "boundary_user_names": ["ml2-dev-user"],
                }
            )
        )
        iam.delete_role_permissions_boundary.assert_called_once_with(
            RoleName="ml2-dev-pipe-role-abc"
        )
        iam.delete_user_permissions_boundary.assert_called_once_with(UserName="ml2-dev-user")

    def test_leaves_a_boundary_that_is_a_different_policy(self):
        """Clearing an unrelated boundary would WIDEN that entity's permissions.

        The entity names come from the producer, not from IAM, so they can name an
        entity whose boundary is some other policy. Stripping it would silently
        remove a still-required cap — a worse outcome than leaving a policy behind.
        """
        iam = self._iam(entities={"PolicyRoles": [], "PolicyUsers": [], "PolicyGroups": []})
        iam.get_role.return_value = {
            "Role": {
                "PermissionsBoundary": {
                    "PermissionsBoundaryArn": "arn:aws:iam::123:policy/some-other-boundary"
                }
            }
        }
        iam.get_user.return_value = {"User": {}}  # no boundary at all
        ResourceDeleter(clients={"iam": iam}).delete(
            self._item(
                extra={
                    "boundary_role_names": ["ml2-dev-pipe-role-abc"],
                    "boundary_user_names": ["ml2-dev-user"],
                }
            )
        )
        iam.delete_role_permissions_boundary.assert_not_called()
        iam.delete_user_permissions_boundary.assert_not_called()
        # The policy delete itself still proceeds.
        iam.delete_policy.assert_called_once()

    def test_non_arn_physical_id_is_rejected(self):
        iam = self._iam()
        with pytest.raises(ValueError, match="is not an ARN"):
            ResourceDeleter(clients={"iam": iam}).delete(
                _item("iam_policy", "ml2-dev-pipe-boundary", 80)
            )
        iam.delete_policy.assert_not_called()


class TestVectorIndexDeletion:
    """The only runtime resource whose omission BLOCKS a stack delete."""

    def test_deletes_with_bucket_from_extra(self):
        s3v = MagicMock()
        ResourceDeleter(clients={"s3vectors": s3v}).delete(
            _item(
                "vector_index",
                "t-123-vector-abcd",
                45,
                extra={"vector_bucket_name": "ml2-dev-vectors"},
            )
        )
        s3v.delete_index.assert_called_once_with(
            vectorBucketName="ml2-dev-vectors", indexName="t-123-vector-abcd"
        )

    def test_missing_bucket_raises(self):
        s3v = MagicMock()
        with pytest.raises(ValueError, match=r"extra\.vector_bucket_name"):
            ResourceDeleter(clients={"s3vectors": s3v}).delete(
                _item("vector_index", "t-123-vector-abcd", 45)
            )
        s3v.delete_index.assert_not_called()

    def test_ordered_before_iam_teardown(self):
        from shared_utilities.runtime_registry import DELETION_ORDER, ResourceType

        assert DELETION_ORDER[ResourceType.VECTOR_INDEX] < DELETION_ORDER[ResourceType.IAM_ROLE]


class TestBedrockKnowledgeBaseDeletion:
    """Per-tenant managed KBs: data source first, then KB, both before IAM."""

    def test_data_source_deletes_with_kb_from_extra(self):
        agent = MagicMock()
        ResourceDeleter(clients={"bedrock-agent": agent}).delete(
            _item(
                "bedrock_data_source",
                "DSABCD1234",
                67,
                extra={"knowledge_base_id": "KBWXYZ9876"},
            )
        )
        agent.delete_data_source.assert_called_once_with(
            knowledgeBaseId="KBWXYZ9876", dataSourceId="DSABCD1234"
        )

    def test_data_source_without_kb_raises(self):
        agent = MagicMock()
        with pytest.raises(ValueError, match=r"extra\.knowledge_base_id"):
            ResourceDeleter(clients={"bedrock-agent": agent}).delete(
                _item("bedrock_data_source", "DSABCD1234", 67)
            )
        agent.delete_data_source.assert_not_called()

    def test_knowledge_base_deletes_by_id(self):
        agent = MagicMock()
        assert ResourceDeleter(clients={"bedrock-agent": agent}).delete(
            _item("bedrock_knowledge_base", "KBWXYZ9876", 68)
        )
        agent.delete_knowledge_base.assert_called_once_with(knowledgeBaseId="KBWXYZ9876")

    def test_missing_knowledge_base_is_noop(self):
        agent = MagicMock()
        agent.delete_knowledge_base.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
            "DeleteKnowledgeBase",
        )
        assert not ResourceDeleter(clients={"bedrock-agent": agent}).delete(
            _item("bedrock_knowledge_base", "KBWXYZ9876", 68)
        )

    def test_conflict_from_attached_data_source_propagates(self):
        agent = MagicMock()
        agent.delete_knowledge_base.side_effect = ClientError(
            {"Error": {"Code": "ConflictException", "Message": "data source attached"}},
            "DeleteKnowledgeBase",
        )
        with pytest.raises(ClientError):
            ResourceDeleter(clients={"bedrock-agent": agent}).delete(
                _item("bedrock_knowledge_base", "KBWXYZ9876", 68)
            )

    def test_ordered_data_source_then_kb_then_iam(self):
        from shared_utilities.runtime_registry import DELETION_ORDER, ResourceType

        assert (
            DELETION_ORDER[ResourceType.BEDROCK_DATA_SOURCE]
            < DELETION_ORDER[ResourceType.BEDROCK_KNOWLEDGE_BASE]
            < DELETION_ORDER[ResourceType.IAM_ROLE]
        )


class TestSecretDeletion:
    def test_force_deletes_without_recovery_window(self):
        """The recovery window keeps the deterministic NAME reserved."""
        sm = MagicMock()
        ResourceDeleter(clients={"secretsmanager": sm}).delete(
            _item(
                "secret",
                "ml2-dev/t-1/integration/i-1",
                63,
                arn="arn:aws:secretsmanager:us-east-1:123:secret:ml2-dev/t-1/integration/i-1-AbCdEf",
            )
        )
        kwargs = sm.delete_secret.call_args.kwargs
        assert kwargs["ForceDeleteWithoutRecovery"] is True
        # Mutually exclusive with ForceDeleteWithoutRecovery in the API.
        assert "RecoveryWindowInDays" not in kwargs

    def test_prefers_the_arn_over_the_name(self):
        sm = MagicMock()
        arn = "arn:aws:secretsmanager:us-east-1:123:secret:ml2-dev/t-1/integration/i-1-AbCdEf"
        ResourceDeleter(clients={"secretsmanager": sm}).delete(
            _item("secret", "ml2-dev/t-1/integration/i-1", 63, arn=arn)
        )
        assert sm.delete_secret.call_args.kwargs["SecretId"] == arn

    def test_already_deleted_is_not_an_error(self):
        sm = MagicMock()
        sm.delete_secret.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "DeleteSecret"
        )
        ResourceDeleter(clients={"secretsmanager": sm}).delete(
            _item("secret", "ml2-dev/t-1/integration/gone", 63)
        )


class TestRekognitionCollectionDeletion:
    def test_deletes_by_collection_id(self):
        rek = MagicMock()
        ResourceDeleter(clients={"rekognition": rek}).delete(
            _item("rekognition_collection", "ml2-dev-t-acme-1a2b3c4d", 64)
        )
        rek.delete_collection.assert_called_once_with(CollectionId="ml2-dev-t-acme-1a2b3c4d")

    def test_already_deleted_is_not_an_error(self):
        rek = MagicMock()
        rek.delete_collection.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "DeleteCollection"
        )
        ResourceDeleter(clients={"rekognition": rek}).delete(
            _item("rekognition_collection", "ml2-dev-t-gone-00000000", 64)
        )


class TestThirdPartyProviderResourceDeletion:
    """A prepared provider resource is deleted with the
    tenant's provider key, read from the Integration secret named in ``extra``."""

    @staticmethod
    def _secrets(api_key: str = "k-1"):
        sm = MagicMock()
        sm.get_secret_value.return_value = {"SecretString": f'{{"apiKey": "{api_key}"}}'}
        return sm

    def test_higgsfield_reference_is_deleted_with_the_tenant_key(self, monkeypatch):
        calls = []

        def fake_delete(self, url, headers):
            calls.append((url, headers))
            return True

        monkeypatch.setattr(ResourceDeleter, "_provider_delete", fake_delete)
        deleted = ResourceDeleter(clients={"secretsmanager": self._secrets("hf-key")}).delete(
            _item(
                "higgsfield_custom_reference",
                "ref-123",
                62,
                extra={"secret_arn": "arn:aws:secretsmanager:us-east-1:1:secret:x"},
            )
        )
        assert deleted is True
        assert calls == [
            (
                "https://platform.higgsfield.ai/v1/custom-references/ref-123",
                {"Authorization": "Key hf-key"},
            )
        ]

    def test_elevenlabs_voice_uses_xi_api_key_and_the_row_endpoint(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            ResourceDeleter,
            "_provider_delete",
            lambda self, url, h: calls.append((url, h)) or False,
        )
        deleted = ResourceDeleter(clients={"secretsmanager": self._secrets("xi")}).delete(
            _item(
                "elevenlabs_voice",
                "v-9",
                62,
                extra={"secret_arn": "arn:x", "endpoint": "https://eu.elevenlabs.test/"},
            )
        )
        # The provider said 404: reported as already absent, not as deleted.
        assert deleted is False
        assert calls == [("https://eu.elevenlabs.test/v1/voices/v-9", {"xi-api-key": "xi"})]

    def test_a_row_without_the_secret_raises_instead_of_reporting_success(self):
        with pytest.raises(ValueError, match=r"extra\.secret_arn"):
            ResourceDeleter(clients={"secretsmanager": self._secrets()}).delete(
                _item("elevenlabs_voice", "v-9", 62)
            )

    def test_ordered_before_the_secret_that_holds_the_key(self):
        from shared_utilities.runtime_registry import deletion_order_for

        for rt in (ResourceType.HIGGSFIELD_CUSTOM_REFERENCE, ResourceType.ELEVENLABS_VOICE):
            assert deletion_order_for(rt) < deletion_order_for(ResourceType.SECRET)


class TestEveryResourceTypeHasADeleter:
    """A type with no deleter raises at sweep time, long after the mistake."""

    def test_dispatch_covers_the_whole_enum(self):
        from shared_utilities.runtime_registry import DELETION_ORDER, ResourceType

        # Every service a deleter may reach, pre-seeded with mocks. An empty
        # clients mapping would make _client() build a REAL boto3 client per
        # service, so the test would depend on region/credential resolution
        # instead of staying offline.
        deleter = ResourceDeleter(
            clients={
                service: MagicMock()
                for service in (
                    "lambda",
                    "logs",
                    "events",
                    "eventbridgev2",
                    "sqs",
                    "stepfunctions",
                    "cloudwatch",
                    "scheduler",
                    "s3",
                    "s3vectors",
                    "secretsmanager",
                    "rekognition",
                    "iam",
                    "ecs",
                    "batch",
                    "bedrock-agent",
                    "sagemaker",
                    "application-autoscaling",
                )
            },
            # A MagicMock endpoint never reports "gone"; do not sleep on it.
            endpoint_wait_seconds=0,
            sleep=lambda _seconds: None,
        )
        for rt in ResourceType:
            assert rt in DELETION_ORDER, f"{rt.value} has no DELETION_ORDER rank"
            # delete() raises ValueError only for an UNKNOWN type; a declared one
            # must reach its handler (and fail on the mock client instead).
            try:
                deleter.delete({"resource_type": rt.value, "physical_id": "x", "extra": {}})
                assert not is_keep_only(rt), f"{rt.value} is keep-only but the deleter accepted it"
            except ValueError as exc:
                if is_keep_only(rt):
                    assert "keep-only" in str(exc)
                    continue
                assert "Unknown resource_type" not in str(exc), (
                    f"{rt.value} is declared but has no deleter in the dispatch table"
                )
            except Exception:  # a client error here is fine — only ValueError matters
                pass


class TestDeletedVersusAlreadyAbsent:
    """The split that makes a wrong identifier visible.

    Regression guard for the shape of the original bug: DeleteRule against the
    wrong event bus returns ResourceNotFoundException, which the sweep used to
    record as a DELETION. A resource the caller just provisioned landing in
    ``already_absent`` is the signal that its record is wrong.
    """

    @staticmethod
    def _events_client(error=None):
        ev = MagicMock()
        ev.get_paginator.return_value.paginate.return_value = [{"Targets": []}]
        if error:
            ev.delete_rule.side_effect = error
        return ev

    def test_real_delete_counts_as_deleted(self):
        deleter = ResourceDeleter(clients={"events": self._events_client()})
        result = sweep_items([_item("eventbridge_rule", "ml2-dev-rule", 30)], deleter=deleter)
        assert (result.deleted_count, result.already_absent_count, result.failed_count) == (1, 0, 0)

    def test_not_found_counts_as_already_absent_not_deleted(self):
        ev = self._events_client(
            ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "DeleteRule")
        )
        result = sweep_items(
            [_item("eventbridge_rule", "ml2-dev-rule", 30)],
            deleter=ResourceDeleter(clients={"events": ev}),
        )
        assert result.deleted_count == 0
        assert result.already_absent_count == 1
        # Still not a failure — the resource is genuinely gone either way.
        assert result.status == "success"

    def test_access_denied_is_still_a_failure(self):
        """A missing grant was always visible; this pins that it stays so."""
        ev = self._events_client(
            ClientError({"Error": {"Code": "AccessDeniedException"}}, "DeleteRule")
        )
        result = sweep_items(
            [_item("eventbridge_rule", "ml2-dev-rule", 30)],
            deleter=ResourceDeleter(clients={"events": ev}),
        )
        assert (result.deleted_count, result.already_absent_count, result.failed_count) == (0, 0, 1)
        assert result.status == "partial_failure"

    def test_to_dict_reports_both_categories(self):
        d = SweepResult(deleted_count=1, already_absent_count=2, failed_count=0).to_dict()
        assert d["deleted_count"] == 1
        assert d["already_absent_count"] == 2


class TestResourceProbe:
    """Read-only verification — the non-destructive half."""

    def test_exists_when_the_api_returns(self):
        lam = MagicMock()
        lam.get_function.return_value = {"Configuration": {}}
        probe = ResourceProbe(clients={"lambda": lam})
        assert probe.probe(_item("lambda", "ml2-dev-fn", 20)) == "exists"

    def test_absent_when_not_found(self):
        lam = MagicMock()
        lam.get_function.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "GetFunction"
        )
        probe = ResourceProbe(clients={"lambda": lam})
        assert probe.probe(_item("lambda", "ml2-dev-fn", 20)) == "absent"

    def test_denied_predicts_an_accessdenied_delete(self):
        """The whole point: predict the failure without causing it."""
        sm = MagicMock()
        sm.describe_secret.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "DescribeSecret"
        )
        probe = ResourceProbe(clients={"secretsmanager": sm})
        assert probe.probe(_item("secret", "ml2-dev/t-1/integration/i-1", 63)) == "denied"

    def test_rule_probe_is_bus_qualified(self):
        ev = MagicMock()
        probe = ResourceProbe(clients={"events": ev})
        probe.probe(
            _item(
                "eventbridge_rule",
                "ml2-dev-pipe-abc-0",
                30,
                extra={"event_bus_name": "ml2-dev-events"},
            )
        )
        ev.describe_rule.assert_called_once_with(
            Name="ml2-dev-pipe-abc-0", EventBusName="ml2-dev-events"
        )

    def test_log_group_probe_uses_the_exact_name(self):
        """DescribeLogGroups needs log-group:*; the probe asks about the one group by name."""
        logs = MagicMock()
        logs.describe_subscription_filters.return_value = {"subscriptionFilters": []}
        probe = ResourceProbe(clients={"logs": logs})
        assert probe.probe(_item("log_group", "/aws/lambda/ml2-dev-fn", 15)) == "exists"
        logs.describe_subscription_filters.assert_called_once_with(
            logGroupName="/aws/lambda/ml2-dev-fn", limit=1
        )
        logs.describe_log_groups.assert_not_called()

    def test_missing_log_group_probe_is_absent(self):
        logs = MagicMock()
        logs.describe_subscription_filters.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "missing"}},
            "DescribeSubscriptionFilters",
        )
        probe = ResourceProbe(clients={"logs": logs})
        assert probe.probe(_item("log_group", "/aws/lambda/ml2-dev-fn", 15)) == "absent"

    def test_unknown_type_reports_unknown_not_exists(self):
        probe = ResourceProbe(clients={})
        assert probe.probe({"resource_type": "nothing_declared", "physical_id": "x"}) == "unknown"

    def test_probe_covers_every_resource_type(self, monkeypatch):
        """A type with no probe silently reports 'unknown' and proves nothing."""

        # Third-party provider probes go over HTTPS with the tenant's key; the key
        # read is a Secrets Manager mock below, the HTTP call is stubbed here.
        monkeypatch.setattr(
            "shared_utilities.resource_sweeper.urllib.request.urlopen",
            lambda *a, **k: MagicMock(__enter__=lambda s: s, __exit__=lambda *x: False),
        )
        clients = {
            s: MagicMock()
            for s in (
                "lambda",
                "logs",
                "events",
                "eventbridgev2",
                "sqs",
                "stepfunctions",
                "cloudwatch",
                "scheduler",
                "s3",
                "s3vectors",
                "secretsmanager",
                "rekognition",
                "iam",
                "ecs",
                "bedrock-agent",
                "bedrock-agentcore-control",
                "batch",
                "sagemaker",
                "application-autoscaling",
            )
        }
        clients["secretsmanager"].get_secret_value.return_value = {
            "SecretString": '{"apiKey": "k"}'
        }
        probe = ResourceProbe(clients=clients)
        missing = [
            rt.value
            for rt in ResourceType
            if probe.probe(
                {
                    "resource_type": rt.value,
                    "physical_id": "x",
                    "arn": "arn:aws:iam::1:policy/x",
                    "extra": {
                        "secret_arn": "arn:aws:secretsmanager:us-east-1:1:secret:x",
                        "bucket_name": "b",
                        "vector_bucket_name": "vb",
                        "knowledge_base_id": "kb",
                        "service_namespace": "sagemaker",
                        "resource_id": "endpoint/x/variant/AllTraffic",
                        "scalable_dimension": "sagemaker:variant:DesiredInstanceCount",
                    },
                }
            )
            == "unknown"
        ]
        assert not missing, f"resource types with no verify probe: {missing}"


class TestVerifyTables:
    @mock_aws
    def test_verify_deletes_nothing_and_keeps_rows(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="svc",
            resource_type=ResourceType.LAMBDA,
            physical_id="ml2-dev-fn",
        )
        lam = MagicMock()
        lam.get_function.return_value = {"Configuration": {}}
        report = verify_tables(
            ["svc-table"],
            region="us-east-1",
            probe=ResourceProbe(clients={"lambda": lam}),
        )
        assert report["counts"]["exists"] == 1
        assert report["status"] == "ok"
        # The row must survive — it is the evidence a post-sweep check diffs on.
        resp = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESOURCE#svc#lambda#ml2-dev-fn"})
        assert "Item" in resp
        lam.delete_function.assert_not_called()

    @mock_aws
    def test_denied_flips_status_to_attention(self):
        table = _create_table()
        RuntimeResourceRegistry(table=table).register(
            tenant_id="t-1",
            service="svc",
            resource_type=ResourceType.LAMBDA,
            physical_id="ml2-dev-fn",
        )
        lam = MagicMock()
        lam.get_function.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "GetFunction"
        )
        report = verify_tables(
            ["svc-table"], region="us-east-1", probe=ResourceProbe(clients={"lambda": lam})
        )
        assert report["counts"]["denied"] == 1
        assert report["status"] == "attention"

    @mock_aws
    def test_a_missing_table_is_reported_and_flips_status_to_attention(self):
        _create_table()
        report = verify_tables(
            ["svc-table", "not-deployed"],
            region="us-east-1",
            probe=ResourceProbe(clients={"lambda": MagicMock()}),
        )
        assert report["scanned_tables"] == ["svc-table"]
        assert report["missing_tables"] == ["not-deployed"]
        assert report["status"] == "attention"

    @mock_aws
    def test_no_missing_tables_is_an_empty_list(self):
        _create_table()
        report = verify_tables(
            ["svc-table"], region="us-east-1", probe=ResourceProbe(clients={"lambda": MagicMock()})
        )
        assert report["missing_tables"] == []
        assert report["status"] == "ok"


class TestSweepResult:
    def test_to_dict(self):
        r = SweepResult(deleted_count=2, failed_count=1)
        r.deleted.append({"resource_type": "lambda", "physical_id": "fn"})
        r.failed.append({"resource_type": "iam_role", "physical_id": "r", "error": "x"})
        d = r.to_dict()
        assert d["status"] == "partial_failure"
        assert d["deleted_count"] == 2
        assert d["failed_count"] == 1


class TestBatchJobDefinitionDeletion:
    """aws_batch nodes register Batch job definitions; the sweeper must know the type."""

    def _deleter(self, batch: MagicMock) -> ResourceDeleter:
        deleter = ResourceDeleter(region="us-east-1")
        deleter._clients["batch"] = batch
        return deleter

    def test_type_is_registered_after_task_definitions_and_before_roles(self):
        from shared_utilities.runtime_registry import deletion_order_for

        assert (
            deletion_order_for(ResourceType.ECS_TASK_DEFINITION)
            < deletion_order_for(ResourceType.BATCH_JOB_DEFINITION)
            < deletion_order_for(ResourceType.IAM_ROLE)
        )

    def test_deregisters_by_arn_when_present(self):
        batch = MagicMock()
        deleter = self._deleter(batch)
        item = _item("batch_job_definition", "ml2-dev-pipe-abc-red_mezzanine:2", 67)
        item["arn"] = "arn:aws:batch:us-east-1:1:job-definition/ml2-dev-pipe-abc-red_mezzanine:2"
        assert deleter.delete(item) is True
        batch.deregister_job_definition.assert_called_once_with(jobDefinition=item["arn"])

    def test_already_inactive_is_idempotent(self):
        batch = MagicMock()
        batch.deregister_job_definition.side_effect = ClientError(
            {"Error": {"Code": "ClientException", "Message": "Job definition is INACTIVE"}},
            "DeregisterJobDefinition",
        )
        assert self._deleter(batch).delete(_item("batch_job_definition", "x:1", 67)) is True

    def test_unknown_definition_maps_to_not_found(self):
        batch = MagicMock()
        batch.deregister_job_definition.side_effect = ClientError(
            {"Error": {"Code": "ClientException", "Message": "Job definition does not exist"}},
            "DeregisterJobDefinition",
        )
        assert self._deleter(batch).delete(_item("batch_job_definition", "x:1", 67)) is False


class TestEventsV2SubscriberDeletion:
    """Runtime pipeline trigger subscribers: deleted by ARN, waiting out the bus slot."""

    ARN = "arn:aws:events:us-east-1:1:subscriber/ml2-dev-pipe-rule-abc-0/zzzzzzzzzzzzzzzzzzzzzzzzz"

    def _item(self):
        return {
            "resource_type": "eventsv2_subscriber",
            "physical_id": self.ARN,
            "arn": self.ARN,
            "extra": {},
        }

    def test_deletes_by_arn(self):
        v2 = MagicMock()
        assert ResourceDeleter(clients={"eventbridgev2": v2}).delete(self._item()) is True
        v2.delete_subscriber.assert_called_once_with(SubscriberArn=self.ARN)

    def test_retries_concurrent_modification(self, monkeypatch):
        import shared_utilities.resource_sweeper as rs

        monkeypatch.setattr(rs.time, "sleep", lambda _s: None)
        v2 = MagicMock()
        v2.delete_subscriber.side_effect = [
            ClientError({"Error": {"Code": "ConcurrentModificationException"}}, "DeleteSubscriber"),
            {},
        ]
        assert ResourceDeleter(clients={"eventbridgev2": v2}).delete(self._item()) is True
        assert v2.delete_subscriber.call_count == 2

    def test_already_gone_is_false(self):
        v2 = MagicMock()
        v2.delete_subscriber.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "DeleteSubscriber"
        )
        assert ResourceDeleter(clients={"eventbridgev2": v2}).delete(self._item()) is False

    def test_deleted_before_the_queue_it_delivers_to(self):
        from shared_utilities.runtime_registry import ResourceType, deletion_order_for

        assert deletion_order_for(ResourceType.EVENTSV2_SUBSCRIBER) < deletion_order_for(
            ResourceType.SQS_QUEUE
        )


class TestPerRowRegion:
    """Each row is deleted and probed in its own region (satellite rows)."""

    @staticmethod
    def _fake_boto3(monkeypatch):
        import shared_utilities.resource_sweeper as rs

        made: dict[tuple[str, str | None], MagicMock] = {}

        def client(service, region_name=None):
            return made.setdefault(
                (service, region_name), MagicMock(name=f"{service}@{region_name}")
            )

        monkeypatch.setattr(rs.boto3, "client", client)
        return made

    def test_delete_uses_the_rows_region_and_falls_back_to_the_default(self, monkeypatch):
        made = self._fake_boto3(monkeypatch)
        deleter = ResourceDeleter(region="us-east-1")
        deleter.delete(_item("lambda", "ml-dev-fn-west", 20, region="us-west-1"))
        deleter.delete(_item("lambda", "ml-dev-fn-home", 20))
        made[("lambda", "us-west-1")].delete_function.assert_called_once_with(
            FunctionName="ml-dev-fn-west"
        )
        made[("lambda", "us-east-1")].delete_function.assert_called_once_with(
            FunctionName="ml-dev-fn-home"
        )

    def test_probe_uses_the_rows_region_and_falls_back_to_the_default(self, monkeypatch):
        made = self._fake_boto3(monkeypatch)
        probe = ResourceProbe(region="us-east-1")
        assert probe.probe(_item("sqs_queue", "ml-dev-q-west", 40, region="us-west-1")) == "exists"
        assert probe.probe(_item("sqs_queue", "ml-dev-q-home", 40)) == "exists"
        made[("sqs", "us-west-1")].get_queue_url.assert_called_once_with(QueueName="ml-dev-q-west")
        made[("sqs", "us-east-1")].get_queue_url.assert_called_once_with(QueueName="ml-dev-q-home")

    def test_injected_clients_still_win(self, monkeypatch):
        made = self._fake_boto3(monkeypatch)
        lam = MagicMock()
        ResourceDeleter(region="us-east-1", clients={"lambda": lam}).delete(
            _item("lambda", "ml-dev-fn", 20, region="us-west-1")
        )
        ResourceProbe(region="us-east-1", clients={"lambda": lam}).probe(
            _item("lambda", "ml-dev-fn", 20, region="us-west-1")
        )
        lam.delete_function.assert_called_once_with(FunctionName="ml-dev-fn")
        lam.get_function.assert_called_once_with(FunctionName="ml-dev-fn")
        assert made == {}


class TestLifecycleRuleDeletion:
    """``s3_lifecycle_rule`` is removed by id with a merge, never a bare DeleteBucketLifecycle
    while a customer rule remains."""

    def _sweeper_with_s3(self, rules):
        from unittest.mock import MagicMock

        from shared_utilities.resource_sweeper import ResourceDeleter

        s3 = MagicMock()
        s3.get_bucket_lifecycle_configuration.return_value = {"Rules": list(rules)}
        return ResourceDeleter(clients={"s3": s3}), s3

    def test_removes_only_our_rule_and_keeps_the_customers(self):
        ours = {"ID": "ml-dev-tier-GLACIER", "Status": "Enabled"}
        theirs = {"ID": "expire-logs", "Status": "Enabled", "Expiration": {"Days": 30}}
        sweeper, s3 = self._sweeper_with_s3([theirs, ours])
        assert sweeper._delete_s3_lifecycle_rule({}, "ml-dev-tier-GLACIER", {"bucket_name": "b"})
        s3.put_bucket_lifecycle_configuration.assert_called_once_with(
            Bucket="b", LifecycleConfiguration={"Rules": [theirs]}
        )
        s3.delete_bucket_lifecycle.assert_not_called()

    def test_the_last_rule_deletes_the_configuration(self):
        sweeper, s3 = self._sweeper_with_s3([{"ID": "ml-dev-tier-GLACIER"}])
        assert sweeper._delete_s3_lifecycle_rule({}, "ml-dev-tier-GLACIER", {"bucket_name": "b"})
        s3.delete_bucket_lifecycle.assert_called_once_with(Bucket="b")

    def test_a_missing_rule_or_bucket_name(self):
        import pytest

        sweeper, _ = self._sweeper_with_s3([{"ID": "other"}])
        assert not sweeper._delete_s3_lifecycle_rule(
            {}, "ml-dev-tier-GLACIER", {"bucket_name": "b"}
        )
        with pytest.raises(ValueError):
            sweeper._delete_s3_lifecycle_rule({}, "ml-dev-tier-GLACIER", {})

    def test_a_deleted_bucket_is_already_absent(self):
        """A connector bucket removed before teardown must not fail the sweep."""
        s3 = MagicMock()
        s3.get_bucket_lifecycle_configuration.side_effect = ClientError(
            {"Error": {"Code": "NoSuchBucket"}}, "GetBucketLifecycleConfiguration"
        )
        result = sweep_items(
            [_item("s3_lifecycle_rule", "ml-dev-tier-GLACIER", 63, extra={"bucket_name": "gone"})],
            deleter=ResourceDeleter(clients={"s3": s3}),
        )
        assert result.failed_count == 0
        assert result.already_absent_count == 1

    def test_probe_reports_a_deleted_bucket_as_absent(self):
        s3 = MagicMock()
        s3.get_bucket_lifecycle_configuration.side_effect = ClientError(
            {"Error": {"Code": "NoSuchBucket"}}, "GetBucketLifecycleConfiguration"
        )
        verdict = ResourceProbe(clients={"s3": s3}).probe(
            _item("s3_lifecycle_rule", "ml-dev-tier-GLACIER", 63, extra={"bucket_name": "gone"})
        )
        assert verdict == "absent"


class TestLegacyS3InventoryConfig:
    """Rows of the retired ``s3_inventory_config`` type still live on older deployments.

    Before this handler came back, every such row raised "Unknown resource_type",
    which failed the sweep and so the DeprovisionStack delete.
    """

    def _row(self, **extra):
        return _item("s3_inventory_config", "ml2-dev-connector-abc-inventory", 62, extra=extra)

    def test_deletes_with_bucket_from_extra(self):
        s3 = MagicMock()
        assert ResourceDeleter(clients={"s3": s3}).delete(self._row(bucket_name="customer-media"))
        s3.delete_bucket_inventory_configuration.assert_called_once_with(
            Bucket="customer-media", Id="ml2-dev-connector-abc-inventory"
        )

    @pytest.mark.parametrize("code", ["NoSuchBucket", "NoSuchConfiguration"])
    def test_a_gone_bucket_or_configuration_is_already_absent(self, code):
        s3 = MagicMock()
        s3.delete_bucket_inventory_configuration.side_effect = ClientError(
            {"Error": {"Code": code}}, "DeleteBucketInventoryConfiguration"
        )
        result = sweep_items(
            [self._row(bucket_name="gone")], deleter=ResourceDeleter(clients={"s3": s3})
        )
        assert result.failed_count == 0
        assert result.already_absent_count == 1

    def test_access_denied_is_still_a_failure(self):
        s3 = MagicMock()
        s3.delete_bucket_inventory_configuration.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "DeleteBucketInventoryConfiguration"
        )
        result = sweep_items(
            [self._row(bucket_name="b")], deleter=ResourceDeleter(clients={"s3": s3})
        )
        assert result.failed_count == 1

    def test_missing_bucket_name_is_a_sweep_failure(self):
        s3 = MagicMock()
        result = sweep_items([self._row()], deleter=ResourceDeleter(clients={"s3": s3}))
        assert result.failed_count == 1
        assert "extra.bucket_name" in result.failed[0]["error"]
        s3.delete_bucket_inventory_configuration.assert_not_called()

    def test_probe(self):
        s3 = MagicMock()
        probe = ResourceProbe(clients={"s3": s3})
        assert probe.probe(self._row(bucket_name="b")) == "exists"
        s3.get_bucket_inventory_configuration.side_effect = ClientError(
            {"Error": {"Code": "NoSuchConfiguration"}}, "GetBucketInventoryConfiguration"
        )
        assert probe.probe(self._row(bucket_name="b")) == "absent"
