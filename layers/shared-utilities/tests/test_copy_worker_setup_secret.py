"""``setup_secret``: a new key for the connector's key secret, answered once."""

from __future__ import annotations

import json
import logging
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from copy_worker_world import PK, make_aws, make_world
from moto import mock_aws
from shared_utilities.copy_worker import hints, setup_secret
from shared_utilities.copy_worker.errors import WorkerError
from shared_utilities.copy_worker.worker import ACTIONS, Worker, answer

OLD_KEY = "old-key-0123456789"
MARKER = "MARKER-KEY-7d41c0ffee-not-a-real-key"


def _now_epoch(world) -> int:
    return int(world.clock().timestamp())


@pytest.fixture
def aws():
    with mock_aws():
        s3, table = make_aws()
        hints.forget_seen()
        yield s3, table, boto3.client("secretsmanager", region_name="us-east-1")


@pytest.fixture
def world(aws):
    s3, table, _ = aws
    return make_world(s3, table)


def make_worker(world, secrets, arn: str | None) -> Worker:
    return Worker(
        table=world.table,
        pk=PK,
        load_settings=lambda: world.settings,
        make_store=lambda _p, _s: world.store,
        parse_hint=lambda _body: None,
        platform=world.platform,
        s3_client=world.s3,
        secrets_client=secrets,
        key_secret_arn=arn,
        now=world.clock,
    )


def make_secret(secrets, document: Any) -> str:
    text = document if isinstance(document, str) else json.dumps(document)
    return secrets.create_secret(Name="key", SecretString=text)["ARN"]


def document_of(secrets, arn: str, stage: str = "AWSCURRENT") -> Any:
    return json.loads(secrets.get_secret_value(SecretId=arn, VersionStage=stage)["SecretString"])


class Counting:
    """The real client, counting the calls that write."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.puts = 0

    def put_secret_value(self, **kw):
        self.puts += 1
        return self.inner.put_secret_value(**kw)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def ask(worker, name="eventKey") -> dict:
    return worker.dispatch({"action": "setup_secret", "name": name})


def test_the_action_is_listed():
    assert "setup_secret" in ACTIONS


def test_a_new_key_is_one_write_with_the_grace_for_the_old_key(aws, world):
    secrets = Counting(aws[2])
    arn = make_secret(aws[2], {"value": OLD_KEY})
    out = ask(make_worker(world, secrets, arn))
    now = _now_epoch(world)
    assert secrets.puts == 1
    assert set(out) == {"name", "value", "previousValidUntil"}
    assert out["name"] == "eventKey"
    assert out["previousValidUntil"] == now + 86_400
    assert isinstance(out["previousValidUntil"], int)
    assert len(out["value"]) == 64 and out["value"].isalnum() and out["value"] != OLD_KEY
    assert document_of(aws[2], arn) == {"value": out["value"], "previousValidUntil": now + 86_400}
    assert document_of(aws[2], arn, "AWSPREVIOUS") == {"value": OLD_KEY}


def test_a_first_key_on_a_value_only_document_is_made(aws, world):
    arn = make_secret(aws[2], {"value": OLD_KEY})
    assert ask(make_worker(world, aws[2], arn))["value"] != OLD_KEY


@pytest.mark.parametrize(
    ("seconds_ago", "busy"), [(59, True), (60, False), (61, False), (0, True), (3600, False)]
)
def test_a_key_made_less_than_a_minute_ago_is_refused(aws, world, seconds_ago, busy):
    secrets = Counting(aws[2])
    made = _now_epoch(world) - seconds_ago
    arn = make_secret(aws[2], {"value": OLD_KEY, "previousValidUntil": made + 86_400})
    worker = make_worker(world, secrets, arn)
    if busy:
        with pytest.raises(WorkerError) as err:
            ask(worker)
        assert (err.value.status, err.value.code) == (409, "SETUP_SECRET_BUSY")
        assert secrets.puts == 0
        assert document_of(aws[2], arn) == {
            "value": OLD_KEY,
            "previousValidUntil": made + 86_400,
        }
    else:
        assert ask(worker)["value"] != OLD_KEY
        assert secrets.puts == 1


def test_a_grace_that_is_not_a_whole_number_does_not_block(aws, world):
    arn = make_secret(aws[2], {"value": OLD_KEY, "previousValidUntil": "soon"})
    assert ask(make_worker(world, aws[2], arn))["value"] != OLD_KEY


@pytest.mark.parametrize("arn", [None, ""])
def test_a_connector_without_a_key_secret_is_not_supported(aws, world, monkeypatch, arn):
    monkeypatch.delenv("WEBHOOK_KEY_SECRET_ARN", raising=False)
    secrets = Counting(aws[2])
    with pytest.raises(WorkerError) as err:
        ask(make_worker(world, secrets, arn))
    assert (err.value.status, err.value.code) == (409, "SETUP_NOT_SUPPORTED")
    assert secrets.puts == 0


def test_the_arn_comes_from_the_environment_when_none_is_given(aws, world, monkeypatch):
    arn = make_secret(aws[2], {"value": OLD_KEY})
    monkeypatch.setenv("WEBHOOK_KEY_SECRET_ARN", arn)
    out = ask(make_worker(world, aws[2], None))
    assert document_of(aws[2], arn)["value"] == out["value"]


def test_a_type_that_declares_no_secret_answers_not_supported_through_answer(
    aws, world, monkeypatch
):
    """The Google worker is this same core with no ``WEBHOOK_KEY_SECRET_ARN``."""
    monkeypatch.delenv("WEBHOOK_KEY_SECRET_ARN", raising=False)
    out = answer(make_worker(world, aws[2], None), {"action": "setup_secret", "name": "eventKey"})
    assert out == {
        "ok": False,
        "error": {
            "status": 409,
            "code": "SETUP_NOT_SUPPORTED",
            "message": "This connector has no key to make",
        },
    }


@pytest.mark.parametrize("name", [None, "", 7, ["eventKey"]])
def test_a_name_that_is_not_text_is_refused_and_nothing_is_written(aws, world, name):
    secrets = Counting(aws[2])
    arn = make_secret(aws[2], {"value": OLD_KEY})
    with pytest.raises(WorkerError) as err:
        make_worker(world, secrets, arn).dispatch({"action": "setup_secret", "name": name})
    assert err.value.status == 400 and secrets.puts == 0


@pytest.mark.parametrize(
    "document",
    ["not json", "[1]", json.dumps({"other": 1}), json.dumps({"value": ""}), "null"],
)
def test_a_secret_that_is_not_in_its_form_is_refused_without_a_write(aws, world, document):
    secrets = Counting(aws[2])
    arn = make_secret(aws[2], document)
    with pytest.raises(WorkerError) as err:
        ask(make_worker(world, secrets, arn))
    assert (err.value.status, err.value.code) == (500, "SETUP_SECRET_UNREADABLE")
    assert secrets.puts == 0


class Refusing:
    """A Secrets Manager whose named call refuses with a message that carries a marker."""

    def __init__(self, inner, fail: str) -> None:
        self.inner, self.fail, self.puts = inner, fail, 0

    def _maybe(self, call: str) -> None:
        if call == self.fail:
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": f"no {MARKER}"}}, call
            )

    def get_secret_value(self, **kw):
        self._maybe("get_secret_value")
        return self.inner.get_secret_value(**kw)

    def get_random_password(self, **kw):
        self._maybe("get_random_password")
        return self.inner.get_random_password(**kw)

    def put_secret_value(self, **kw):
        self.puts += 1
        self._maybe("put_secret_value")
        return self.inner.put_secret_value(**kw)


@pytest.mark.parametrize("fail", ["get_secret_value", "get_random_password", "put_secret_value"])
def test_a_refusal_by_secrets_manager_leaves_the_secret_as_it_was_and_names_no_value(
    aws, world, fail, caplog
):
    # INFO: botocore's own DEBUG lines print every response body of the moto calls (a test
    # artifact: Lambda does not run botocore at DEBUG); the worker's records are all INFO up.
    caplog.set_level(logging.INFO)
    arn = make_secret(aws[2], {"value": OLD_KEY})
    before = aws[2].describe_secret(SecretId=arn)["VersionIdsToStages"]
    worker = make_worker(world, Refusing(aws[2], fail), arn)
    out = answer(worker, {"action": "setup_secret", "name": "eventKey"})
    assert out["ok"] is False
    assert (out["error"]["status"], out["error"]["code"]) == (502, "SETUP_SECRET_UNAVAILABLE")
    assert MARKER not in json.dumps(out) and OLD_KEY not in json.dumps(out)
    assert MARKER not in caplog.text and OLD_KEY not in caplog.text
    assert aws[2].describe_secret(SecretId=arn)["VersionIdsToStages"] == before
    assert document_of(aws[2], arn) == {"value": OLD_KEY}


def test_a_connector_being_deleted_is_refused_and_one_waiting_for_setup_is_not(aws, world):
    secrets = Counting(aws[2])
    arn = make_secret(aws[2], {"value": OLD_KEY})
    worker = make_worker(world, secrets, arn)
    assert ask(worker)["value"]  # no rows at all: a connector still waiting for its setup
    world.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    with pytest.raises(WorkerError) as err:
        ask(worker)
    assert err.value.code == "CONNECTOR_CLOSING" and secrets.puts == 1


class Marking:
    """A Secrets Manager that makes one known key, so a test can look for it."""

    def __init__(self, document: dict) -> None:
        self.document, self.written = document, []

    def get_secret_value(self, **kw):
        return {"SecretString": json.dumps(self.document)}

    def get_random_password(self, **kw):
        return {"RandomPassword": MARKER}

    def put_secret_value(self, **kw):
        self.written.append(kw["SecretString"])


def test_the_key_reaches_no_log_record_and_no_stored_row(world, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = Marking({"value": OLD_KEY})
    worker = make_worker(world, secrets, "arn:key")
    out = answer(worker, {"action": "setup_secret", "name": "eventKey"})
    assert out["result"]["value"] == MARKER  # the answer is the one place it appears
    assert json.loads(secrets.written[0])["value"] == MARKER
    assert MARKER not in caplog.text
    assert all(MARKER not in repr(record.__dict__) for record in caplog.records)
    stored = world.table.scan()["Items"]
    assert MARKER not in json.dumps(stored, default=str)


def test_the_module_names_the_variable_the_platform_sets():
    assert setup_secret.KEY_SECRET_ARN_VARIABLE == "WEBHOOK_KEY_SECRET_ARN"
