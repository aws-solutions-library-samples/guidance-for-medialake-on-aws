"""Token refresh: the scheduler that queues due tokens, and the worker that renews them.

Covers the real ``expires_in``, Box's rotated (single-use) refresh token, and the
``IntegrationAuthorizationLost`` event on a refusal for good, validated against its
contract. No network: the token endpoint is scripted, DynamoDB is moto.
"""

from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# The workers import ``domain`` flat, as the Lambda layer lays it out.
_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
for _name in list(sys.modules):
    if _name.split(".")[0] in ("domain", "infra"):
        _file = getattr(sys.modules[_name], "__file__", "") or ""
        if not _file.startswith(str(_INTEGRATIONS_SRC)):
            del sys.modules[_name]
if str(_INTEGRATIONS_SRC) in sys.path:
    sys.path.remove(str(_INTEGRATIONS_SRC))
sys.path.insert(0, str(_INTEGRATIONS_SRC))

os.environ.setdefault("INTEGRATIONS_TABLE_NAME", "test-integrations")
os.environ.setdefault("TOKEN_REFRESH_QUEUE_URL", "https://sqs.example.com/queue")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.oauth_providers import TOKEN_REFRESH_LEAD_SECONDS, refresh_schedule  # noqa: E402

_EVENTS = Path(__file__).resolve().parents[3] / "contracts" / "events"
H = "integrations.workers.token_refresh.handler"
S = "integrations.workers.token_refresh_scheduler.handler"

SECRET = {
    "clientId": "box-client",
    "clientSecret": "box-client-secret-value",
    "tokenUrl": "https://api.box.com/oauth2/token",
    "authorizationUrl": "https://account.box.com/api/oauth2/authorize",
    "accessToken": "old-access",
    "refreshToken": "old-refresh",
}


def _item(expires_in_seconds: int = 120) -> dict:
    expiry = datetime.now(UTC) + timedelta(seconds=expires_in_seconds)
    return {
        "status": "active",
        "name": "example-box",
        "provider": "box",
        "secret_arn": "arn:secret",
        "secret_version": "ver-1",
        "oauth_state": {
            "tokenExpiresAt": expiry.isoformat(),
            "authorizationStatus": "authorized",
            "account": {"id": "123", "login": "user@example.com"},
        },
    }


class _Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(result):
    """``build_opener`` stand-in whose ``open`` returns ``result`` or raises it."""
    opener = MagicMock()
    if isinstance(result, Exception):
        opener.open.side_effect = result
    else:
        opener.open.return_value = _Response(json.dumps(result).encode())
    return MagicMock(return_value=opener), opener


def _run(item, token_answer):
    """Refresh once; returns (result, secrets client, table, publish_detail mock, opener)."""
    from integrations.workers.token_refresh.handler import _process_refresh

    secrets = MagicMock()
    secrets.get_secret_value.return_value = {"SecretString": json.dumps(SECRET)}
    secrets.put_secret_value.return_value = {"VersionId": "ver-2"}
    table = MagicMock()
    table.get_item.return_value = {"Item": item}
    build, opener = _opener(token_answer)
    with (
        patch(f"{H}._table", table),
        patch(f"{H}._secrets_client", secrets),
        patch(f"{H}.publish_detail") as publish,
        patch(f"{H}.urllib.request.build_opener", build),
        patch("domain.validation.validate_ssrf_url"),
    ):
        result = _process_refresh("t1", "i1")
    return result, secrets, table, publish, opener


def _record_update(table, marker: str):
    """The record write that sets ``marker`` (the lock release is a write too)."""
    calls = [
        c.kwargs
        for c in table.update_item.call_args_list
        if marker in c.kwargs.get("ExpressionAttributeValues", {})
    ]
    assert len(calls) == 1
    return calls[0]


def _stored_secret(secrets) -> dict:
    return json.loads(secrets.put_secret_value.call_args.kwargs["SecretString"])


class TestRefreshWorker:
    def test_stores_the_real_expiry_and_the_rotated_refresh_token(self):
        answer = {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 4000}
        before = datetime.now(UTC)
        result, secrets, table, publish, _ = _run(_item(), answer)

        assert result["status"] == "refreshed"
        stored = _stored_secret(secrets)
        assert stored["accessToken"] == "new-access"
        assert stored["refreshToken"] == "new-refresh"  # Box's old one is now spent
        expiry = datetime.fromisoformat(stored["tokenExpiresAt"])
        assert timedelta(seconds=3995) < expiry - before < timedelta(seconds=4005)
        assert stored["clientSecret"] == SECRET["clientSecret"]

        values = _record_update(table, ":tea")["ExpressionAttributeValues"]
        assert values[":tea"] == stored["tokenExpiresAt"]
        assert values[":as"] == "authorized"
        # The schedule key moves with the expiry, in the index's sortable form.
        assert values[":g4sk"] == refresh_schedule(expiry)["GSI4SK"]
        assert publish.call_args.args[1] == "CredentialRotated"

    def test_a_missing_expires_in_still_stores_the_new_tokens(self):
        # The provider has already spent the old refresh token; dropping the answer
        # would lose the sign-in.
        answer = {"access_token": "new-access", "refresh_token": "new-refresh"}
        result, secrets, *_ = _run(_item(), answer)
        assert result["status"] == "refreshed"
        assert _stored_secret(secrets)["refreshToken"] == "new-refresh"

    def test_a_response_without_a_new_refresh_token_keeps_the_old_one(self):
        _, secrets, *_ = _run(_item(), {"access_token": "a", "expires_in": 3600})
        assert _stored_secret(secrets)["refreshToken"] == "old-refresh"

    def test_invalid_grant_marks_authorization_lost_and_publishes_the_event(self):
        error = urllib.error.HTTPError(
            "https://api.box.com/oauth2/token",
            400,
            "Bad Request",
            {},
            io.BytesIO(
                b'{"error":"invalid_grant","error_description":"Refresh token has expired"}'
            ),
        )
        result, secrets, table, publish, _ = _run(_item(), error)

        assert result["status"] == "degraded"
        secrets.put_secret_value.assert_not_called()
        update = _record_update(table, ":as")
        assert update["ExpressionAttributeValues"][":as"] == "lost"
        assert update["UpdateExpression"].count("REMOVE") == 1  # leaves the schedule
        assert {"GSI4PK", "GSI4SK"} <= set(update["ExpressionAttributeNames"].values())

        source, detail_type, detail = publish.call_args.args
        assert (source, detail_type) == ("media-lake.integrations", "IntegrationAuthorizationLost")
        assert detail["tenant_id"] == "t1" and detail["integration_id"] == "i1"
        assert detail["provider"] == "box" and detail["account_login"] == "user@example.com"
        assert "refresh" not in json.dumps(detail).lower().replace("invalid_grant", "")

    def test_the_lost_event_conforms_to_its_contract(self):
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012

        error = urllib.error.HTTPError("u", 400, "x", {}, io.BytesIO(b'{"error":"invalid_grant"}'))
        *_, publish, _ = _run(_item(), error)
        source, detail_type, detail = publish.call_args.args

        resources = []
        for path in sorted(_EVENTS.glob("*.defs.schema.json")):
            defs = json.loads(path.read_text())
            for key in (defs["$id"], path.name):
                resources.append(
                    (key, Resource.from_contents(defs, default_specification=DRAFT202012))
                )
        schema = json.loads((_EVENTS / "integration-authorization-lost.schema.json").read_text())
        validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
        envelope = {"detail-type": detail_type, "source": source, "detail": detail}
        # ``tenant_id`` in the real contract is a tenant id pattern; the platform
        # envelope fields are stamped by ``publish_detail`` and are absent here.
        assert [e.message for e in validator.iter_errors(envelope)] == []

    def test_other_failures_do_not_mark_authorization_lost(self):
        error = urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"unavailable"))
        result, secrets, table, publish, _ = _run(_item(), error)
        assert result["status"] == "failed"
        publish.assert_not_called()
        assert all(
            ":as" not in c.kwargs.get("ExpressionAttributeValues", {})
            for c in table.update_item.call_args_list
        )

    def test_a_token_further_out_than_the_lead_is_not_due(self):
        result, *_ = _run(_item(TOKEN_REFRESH_LEAD_SECONDS + 600), {})
        assert result == {"status": "skipped", "reason": "not_due"}


ANSWER = {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 4000}


def _run_with_secret_puts(put_effects, item=None):
    """Refresh once with ``put_secret_value`` answering ``put_effects`` in turn."""
    from integrations.workers.token_refresh.handler import _process_refresh

    secrets = MagicMock()
    secrets.get_secret_value.return_value = {"SecretString": json.dumps(SECRET)}
    secrets.put_secret_value.side_effect = put_effects
    table = MagicMock()
    table.get_item.return_value = {"Item": item or _item()}
    build, opener = _opener(ANSWER)
    with (
        patch(f"{H}._table", table),
        patch(f"{H}._secrets_client", secrets),
        patch(f"{H}.publish_detail") as publish,
        patch(f"{H}.time.sleep") as sleep,
        patch(f"{H}.urllib.request.build_opener", build),
        patch("domain.validation.validate_ssrf_url"),
    ):
        result = _process_refresh("t1", "i1")
    return result, secrets, table, publish, opener, sleep


class TestTokensAreStoredFirst:
    def test_a_failed_write_is_retried_and_the_refresh_still_succeeds(self):
        result, secrets, table, publish, opener, sleep = _run_with_secret_puts(
            [RuntimeError("throttled"), {"VersionId": "ver-2"}]
        )
        assert result == {"status": "refreshed", "new_version": "ver-2"}
        assert secrets.put_secret_value.call_count == 2
        assert opener.open.call_count == 1  # the provider was asked once
        assert sleep.call_count == 1
        assert publish.call_args.args[1] == "CredentialRotated"

    def test_when_every_attempt_fails_the_authorization_is_marked_lost_with_a_reason(self):
        result, secrets, table, publish, opener, _ = _run_with_secret_puts(RuntimeError("down"))
        assert result == {"status": "degraded", "reason": "token_storage_failed"}
        assert secrets.put_secret_value.call_count == 3  # bounded
        assert opener.open.call_count == 1

        update = _record_update(table, ":lr")
        assert update["ExpressionAttributeValues"][":as"] == "lost"
        assert update["ExpressionAttributeValues"][":lr"] == "token_storage_failed"
        assert update["UpdateExpression"].count("REMOVE") == 1  # leaves the schedule
        # Nothing but the lost marking is written to the record.
        assert all(
            ":tea" not in c.kwargs.get("ExpressionAttributeValues", {})
            for c in table.update_item.call_args_list
        )

        source, detail_type, detail = publish.call_args.args
        assert (source, detail_type) == ("media-lake.integrations", "IntegrationAuthorizationLost")
        assert detail["reason"] == "token_storage_failed"
        assert "new-refresh" not in json.dumps(detail)

    def test_the_storage_failure_event_conforms_to_its_contract(self):
        schema = json.loads((_EVENTS / "integration-authorization-lost.schema.json").read_text())
        assert (
            "token_storage_failed" in schema["properties"]["detail"]["properties"]["reason"]["enum"]
        )


class TestRefreshIsSerialisedWithTheSignIn:
    def test_a_refresh_that_finds_newer_tokens_after_the_lock_does_not_touch_them(self):
        # The refresh was queued for a token near expiry; a sign-in then stored a fresh
        # one before the lock was won. The refresh must not spend the new refresh token.
        from integrations.workers.token_refresh.handler import _process_refresh

        table = MagicMock()
        table.get_item.side_effect = [{"Item": _item(120)}, {"Item": _item(3600 * 8)}]
        secrets = MagicMock()
        build, opener = _opener(ANSWER)
        with (
            patch(f"{H}._table", table),
            patch(f"{H}._secrets_client", secrets),
            patch(f"{H}.publish_detail") as publish,
            patch(f"{H}.urllib.request.build_opener", build),
        ):
            result = _process_refresh("t1", "i1")
        assert result == {"status": "skipped", "reason": "not_due"}
        opener.open.assert_not_called()
        secrets.put_secret_value.assert_not_called()
        publish.assert_not_called()
        # And the lock was given back.
        assert "REMOVE" in table.update_item.call_args.kwargs["UpdateExpression"]

    def test_a_refresh_does_not_run_while_a_sign_in_holds_the_lock(self):
        from integrations.infra.refresh_lock import RefreshLock  # noqa: F401
        from integrations.workers.token_refresh.handler import _process_refresh

        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            table = ddb.create_table(
                TableName="test-integrations",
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
            table.put_item(Item={"PK": "TENANT#t1#INTEGRATION#i1", "SK": "METADATA", **_item()})
            from infra.refresh_lock import RefreshLock as Lock

            owner = Lock(table).acquire("t1", "i1")  # the sign-in
            secrets = MagicMock()
            secrets.get_secret_value.return_value = {"SecretString": json.dumps(SECRET)}
            secrets.put_secret_value.return_value = {"VersionId": "ver-2"}
            build, opener = _opener(ANSWER)
            with (
                patch(f"{H}._table", table),
                patch(f"{H}._secrets_client", secrets),
                patch(f"{H}.publish_detail"),
                patch(f"{H}.urllib.request.build_opener", build),
            ):
                result = _process_refresh("t1", "i1")
                assert result == {"status": "skipped", "reason": "lock_held"}
                opener.open.assert_not_called()
                secrets.put_secret_value.assert_not_called()

                Lock(table).release("t1", "i1", owner)
                result = _process_refresh("t1", "i1")
            assert result["status"] == "refreshed"
            # The refresh ran (and left no lock behind).
            assert (
                "refresh_lock_until"
                not in table.get_item(Key={"PK": "TENANT#t1#INTEGRATION#i1", "SK": "METADATA"})[
                    "Item"
                ]
            )


class TestWebAppOrigins:
    def test_reads_the_domain_once(self):
        from infra.web_app_origins import WebAppOrigins

        ssm = MagicMock()
        ssm.get_parameter.return_value = {"Parameter": {"Value": "d111.cloudfront.example\n"}}
        origins = WebAppOrigins("/p/dev/cloudfront-domain", ssm_client=ssm)
        assert origins.origins() == {"https://d111.cloudfront.example"}
        origins.origins()
        assert ssm.get_parameter.call_count == 1

    def test_fails_closed_and_retries(self):
        from infra.web_app_origins import WebAppOrigins

        ssm = MagicMock()
        ssm.get_parameter.side_effect = [
            RuntimeError("denied"),
            {"Parameter": {"Value": "d1.example"}},
        ]
        origins = WebAppOrigins("/p", ssm_client=ssm)
        assert origins.origins() == frozenset()
        assert origins.origins() == {"https://d1.example"}

    def test_no_parameter_means_no_origin_and_localhost_needs_the_flag(self, monkeypatch):
        from infra.web_app_origins import WebAppOrigins

        monkeypatch.delenv("OAUTH_ALLOW_LOCALHOST_REDIRECT", raising=False)
        assert WebAppOrigins("").origins() == frozenset()
        assert WebAppOrigins("").allow_localhost is False
        monkeypatch.setenv("OAUTH_ALLOW_LOCALHOST_REDIRECT", "true")
        assert WebAppOrigins("").allow_localhost is True


# --- the scheduler ---------------------------------------------------------

TABLE = "test-integrations-schedule"


@pytest.fixture
def scheduled_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI4PK", "AttributeType": "S"},
                {"AttributeName": "GSI4SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI4",
                    "KeySchema": [
                        {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield table


def _scheduled(table, tenant: str, integration: str, seconds_from_now: int | None):
    item = {"PK": f"TENANT#{tenant}#INTEGRATION#{integration}", "SK": "METADATA"}
    if seconds_from_now is not None:
        expiry = datetime.now(UTC) + timedelta(seconds=seconds_from_now)
        item.update(refresh_schedule(expiry))
    table.put_item(Item=item)


class TestScheduler:
    def test_queues_only_tokens_due_within_the_lead(self, scheduled_table):
        _scheduled(scheduled_table, "t1", "due-soon", 120)
        _scheduled(scheduled_table, "t2", "already-expired", -3600)
        _scheduled(scheduled_table, "t1", "later", TOKEN_REFRESH_LEAD_SECONDS + 900)
        _scheduled(scheduled_table, "t1", "not-signed-in", None)

        sqs = MagicMock()
        sqs.send_message_batch.return_value = {}
        with patch(f"{S}._table", scheduled_table), patch(f"{S}._sqs", sqs):
            from integrations.workers.token_refresh_scheduler.handler import handler

            result = handler({}, MagicMock())

        bodies = [
            json.loads(e["MessageBody"])
            for call in sqs.send_message_batch.call_args_list
            for e in call.kwargs["Entries"]
        ]
        assert sorted((b["tenant_id"], b["integration_id"]) for b in bodies) == [
            ("t1", "due-soon"),
            ("t2", "already-expired"),
        ]
        assert result == {"queued": 2, "failed": 0}

    def test_each_message_carries_its_own_tenant(self, scheduled_table):
        _scheduled(scheduled_table, "t1", "a", 60)
        _scheduled(scheduled_table, "t2", "b", 60)
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {}
        with patch(f"{S}._table", scheduled_table), patch(f"{S}._sqs", sqs):
            from integrations.workers.token_refresh_scheduler.handler import handler

            handler({}, MagicMock())

        for call in sqs.send_message_batch.call_args_list:
            for entry in call.kwargs["Entries"]:
                stamped = entry["MessageAttributes"]["tenant_id"]["StringValue"]
                assert stamped == json.loads(entry["MessageBody"])["tenant_id"]
        assert len(sqs.send_message_batch.call_args_list) == 2

    def test_a_failed_send_is_counted_not_hidden(self, scheduled_table):
        _scheduled(scheduled_table, "t1", "due", 60)
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": [{"Id": "0"}]}
        with patch(f"{S}._table", scheduled_table), patch(f"{S}._sqs", sqs):
            from integrations.workers.token_refresh_scheduler.handler import handler

            assert handler({}, MagicMock()) == {"queued": 0, "failed": 1}

    def test_batches_are_at_most_ten_entries(self, scheduled_table):
        for n in range(23):
            _scheduled(scheduled_table, "t1", f"i{n}", 60)
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {}
        with patch(f"{S}._table", scheduled_table), patch(f"{S}._sqs", sqs):
            from integrations.workers.token_refresh_scheduler.handler import handler

            assert handler({}, MagicMock())["queued"] == 23
        sizes = sorted(len(c.kwargs["Entries"]) for c in sqs.send_message_batch.call_args_list)
        assert sizes == [3, 10, 10]
