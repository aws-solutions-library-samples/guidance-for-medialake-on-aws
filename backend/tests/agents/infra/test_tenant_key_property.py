"""Property test: every key an adapter writes carries the tenant.

hypothesis drives a sweep of tenant / id values through every write path of
every repository adapter; each example asserts that every row the adapters wrote
has a partition key that carries that example's tenant — either the bare
``TENANT#{tenant}`` partition or the sparse run key ``TENANT#{tenant}#RUN#...``.
Model profiles are the one deliberate exception (platform-curated).

Each example runs in its own moto context so writes never leak across examples.
"""

from __future__ import annotations

import boto3
import infra.fabric_repositories as fr  # noqa: E402
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# The tenant key helpers reject empty ids and '#' is the key separator; keep ids
# to safe, short characters so the sweep exercises shapes, not DynamoDB limits.
_IDS = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd"), whitelist_characters="-_"),
    min_size=1,
    max_size=12,
)


def _carries_tenant(pk: str, tenant_id: str) -> bool:
    prefix = f"TENANT#{tenant_id}"
    return pk == prefix or pk.startswith(prefix + "#")


def _make_table(dynamodb):
    return dynamodb.create_table(
        TableName="t",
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


@settings(max_examples=50, deadline=None)
@given(tenant_id=_IDS, entity_id=_IDS)
def test_every_key_carries_caller_tenant(tenant_id, entity_id):
    import os

    os.environ["AGENTS_TABLE_NAME"] = "t"
    from shared_utilities.tenant_keys import validate_tenant_pk

    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = _make_table(dynamodb)

        fr.RunRepository(table=table).put(_run(run_id=entity_id, tenant_id=tenant_id))
        fr.SessionRepository(table=table).put(_session(session_id=entity_id, tenant_id=tenant_id))
        fr.MessageRepository(table=table, tenant_id=tenant_id).append(
            _message(session_id=entity_id)
        )
        fr.PreferenceRepository(table=table).put(_pref(tenant_id=tenant_id, agent_id=entity_id))
        fr.ActionRepository(table=table).put_action(_action(tenant_id=tenant_id, run_id=entity_id))
        fr.InterruptRepository(table=table).put(_interrupt(tenant_id=tenant_id, run_id=entity_id))
        fr.IdempotencyRepository(table=table).put_in_progress(
            f"{tenant_id}|route", "k", tenant_id=tenant_id, request_hash="h"
        )
        fr.RunRepository(table=table).put_erased_marker(
            tenant_id, created_at="2026-10-25T00:00:00Z"
        )

        from boto3.dynamodb.conditions import Attr

        rows = table.scan(FilterExpression=Attr("record_type").begins_with("fabric_"))["Items"]
        assert rows, "no rows were written"
        for item in rows:
            pk = item["PK"]
            if item["record_type"] == "fabric_due_pointer":
                # Due pointers live in the platform sweep partitions by design
                # (FABRIC#DUE#*); the tenant is in the sort key instead.
                assert pk.startswith("FABRIC#DUE#")
                assert item["SK"].split("#")[-2] == tenant_id or f"#{tenant_id}#" in item["SK"]
                assert item["tenant_id"] == tenant_id
                continue
            assert pk.startswith("TENANT#"), f"{item['record_type']} key {pk!r} is not tenant-keyed"
            assert _carries_tenant(pk, tenant_id), (
                f"{item['record_type']} {pk!r} not under {tenant_id}"
            )
            # The sparse run key also survives the strict tenant_guard check.
            if item["SK"] == "META" and item["record_type"] == "fabric_run":
                assert validate_tenant_pk(pk) == tenant_id


# -- factories (local so the property test is self-contained) ----------------


def _run(**overrides):
    from domain.models import Run, RunKind, RunStatus

    base = {
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": RunKind.CHAT,
        "status": RunStatus.STARTING,
        "actor": {"type": "user", "id": "u-1", "on_behalf_of": None},
        "root_run_id": "run-1",
        "root_run_kind": RunKind.CHAT,
        "remaining_delegation_depth": 3,
        "policy_snapshot_id": "ps-1",
        "cap": {"permissions": None, "source": "none"},
        "teams": {"team_ids": [], "source": "none", "taken_at": "2026-10-25T00:00:00Z"},
        "memory_enabled": True,
        "trace_id": "trace-1",
        "correlation_id": "corr-1",
        "expires_at": "2026-10-25T01:00:00Z",
        "started_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    base["root_run_id"] = base["run_id"]
    return Run(**base)


def _session(**overrides):
    from domain.models import FabricSession

    base = {
        "session_id": "s-1",
        "tenant_id": "t-1",
        "user_id": "u-1",
        "agent_id": "a-1",
        "title": "t",
        "created_at": "2026-10-25T00:00:00Z",
        "updated_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return FabricSession(**base)


def _message(**overrides):
    from domain.models import FabricMessage

    base = {
        "session_id": "s-1",
        "sequence": 0,
        "role": "user",
        "parts": [{"type": "text", "payload": {"text": "hi"}}],
        "created_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return FabricMessage(**base)


def _pref(**overrides):
    from domain.models import UserAgentPreference

    base = {
        "tenant_id": "t-1",
        "user_id": "u-1",
        "agent_id": "a-1",
        "default_model_profile_id": "mp-1",
        "updated_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return UserAgentPreference(**base)


def _action(**overrides):
    from domain.models import Action, ActionStatus, EffectClass

    base = {
        "action_id": "act-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "requested_by": {"type": "agent", "id": "a-1"},
        "tool_ref": "tool-1",
        "input_digest": "sha256:deadbeef",
        "effect_class": EffectClass.WRITE,
        "policy_decision_id": "pd-1",
        "idempotency_key": "ik-1",
        "status": ActionStatus.PROPOSED,
        "created_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return Action(**base)


def _interrupt(**overrides):
    from domain.models import InterruptKind, RunInterrupt

    base = {
        "interrupt_id": "int-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "root_run_id": "run-1",
        "kind": InterruptKind.APPROVAL,
        "message": "",
        "url": "https://ui/interrupts/int-1",
        "approver_rule": {"rule": "actor", "userId": "u-1", "teamIds": []},
        "opened_at": "2026-10-25T00:00:00Z",
        "expires_at": "2026-10-26T00:00:00Z",
    }
    base.update(overrides)
    return RunInterrupt(**base)
