"""The hooks queue, the signed platform calls and the Lambda entry points."""

from __future__ import annotations

import json
import urllib.error
from types import SimpleNamespace

import boto3
import pytest
from platform_api import NotSignedIn, Platform, PlatformError

from tests import world
from tests.world import PK, watch

# --------------------------------------------------------------------------------- hooks


def hint(
    source_id="100",
    source_type="file",
    kind="box.notification",
    message_id="m1",
    trigger="FILE.UPLOADED",
    webhook_id="w1",
    event_id=None,
):
    """A message as the webhooks service puts it on the hooks queue (``hint`` is the part
    the worker reads)."""
    body = {
        "v": 1,
        "kind": kind,
        "receivedAt": "2026-12-09T12:00:00Z",
        "hint": {
            "trigger": trigger,
            "eventId": event_id or f"ev-{message_id}",
            "createdAt": "2026-12-09T11:59:59Z",
            "sourceType": source_type,
            "sourceId": source_id,
            "webhookId": webhook_id,
        },
    }
    return {"eventSource": "aws:sqs", "messageId": message_id, "body": json.dumps(body)}


@pytest.fixture(autouse=True)
def _fresh_hooks():
    import hooks

    hooks.forget_seen()


def own_webhook(table, ref="10", webhook_id="w1"):
    """The folder's state row names its Box webhook, as an activation leaves it."""
    from state import Rows

    Rows(table, PK).set_source_state(ref, {"webhook_id": webhook_id})


def test_a_hint_makes_the_worker_look_and_copy(make_worker, table, box, sqs):
    import hooks

    box.add_folder("10", "M")
    box.add_file("100", "a.mov", "10")
    watch(table, "10")
    own_webhook(table)
    answer = hooks.handle_batch(
        make_worker(), {"Records": [hint(message_id="a"), hint(message_id="b")]}
    )
    assert answer == {"batchItemFailures": []}
    assert [m["fileId"] for m in sqs.messages] == ["100"]  # twice named, once looked up


def test_a_hint_about_a_folder_starts_a_walk(make_worker, table, box, lam):
    import hooks

    box.add_folder("10", "M")
    watch(table, "10")
    own_webhook(table)
    hooks.handle_batch(make_worker(), {"Records": [hint("10", "folder", trigger="FOLDER.CREATED")]})
    assert lam.invoked[-1]["action"] == "walk"


def test_a_hint_is_not_trusted_for_what_it_says(make_worker, table, box, sqs):
    import hooks

    box.add_folder("10", "M")
    box.add_folder("20", "Other")
    box.add_file("100", "a.mov", "20")  # Box says: not in a watched folder
    watch(table, "10")
    own_webhook(table)
    hooks.handle_batch(make_worker(), {"Records": [hint()]})
    assert sqs.sent == []


def test_unreadable_hints_are_dropped_and_failed_look_ups_are_retried(make_worker, table, box):
    import hooks

    watch(table, "10")
    own_webhook(table)
    box.get_file = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    records = [
        hint(kind="tams.notification", message_id="a"),
        hint(source_id="x", message_id="b"),
        {"eventSource": "aws:sqs", "messageId": "c", "body": "not json"},
        hint(message_id="d"),
    ]
    assert hooks.handle_batch(make_worker(), {"Records": records}) == {
        "batchItemFailures": [{"itemIdentifier": "d"}]
    }


def test_sqs_events_are_recognised():
    import hooks

    assert hooks.is_sqs_event({"Records": [hint()]})
    assert not hooks.is_sqs_event({"action": "tick"}) and not hooks.is_sqs_event({"Records": []})


# ------------------------------------------------------------------------------- platform


class Resp:
    def __init__(self, status, body):
        self.status, self._body = status, json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        status, body = self.answers.pop(0)
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url,
                status,
                "x",
                {},
                __import__("io").BytesIO(json.dumps(body).encode()),
            )
        return Resp(status, body)


class Secrets:
    def __init__(self, secret):
        self.secret, self.reads = secret, 0

    def get_secret_value(self, **kw):
        self.reads += 1
        return {"SecretString": json.dumps(self.secret)}


CREDS = SimpleNamespace(access_key="AK", secret_key="SK", token="T")
BASE = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


def platform(opener, secrets=None):
    return Platform(
        base_url=BASE,
        tenant_id="t-1",
        connector_id="c-1",
        opener=opener,
        secrets_client=secrets,
        credentials=CREDS,
        region="us-east-1",
        clock=lambda: 0.0,
    )


def test_calls_carry_the_signed_service_identity():
    opener = Opener((200, {"data": {"assetId": "a-1"}}))
    assert platform(opener).find_asset("s3-1", "p/1/a b.mov") == "a-1"
    request = opener.requests[0]
    headers = {k.lower(): v for k, v in request.header_items()}
    assert "rootId=s3-1&key=p%2F1%2Fa%20b.mov" in request.full_url
    assert headers["x-source-service"] == "connector-worker" and headers["x-tenant-id"] == "t-1"
    assert "x-ml-identity-proof" in headers and "authorization" in headers


def test_find_asset_is_none_until_registered():
    assert platform(Opener((404, {}))).find_asset("s3-1", "k") is None
    with pytest.raises(PlatformError):
        platform(Opener((500, {}))).find_asset("s3-1", "k")


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (200, {}, "ok"),
        (409, {"error": {"code": "SOURCE_FACTS_STALE"}}, "stale"),
        (404, {}, "missing"),
    ],
)
def test_source_facts_answers(status, payload, expected):
    opener = Opener((status, payload))
    assert platform(opener).put_source_facts("a-1", {"fileId": "1"}) == expected
    assert opener.requests[0].get_method() == "PUT"
    assert opener.requests[0].full_url.endswith("/assets/a-1/source-facts")


def test_other_refusals_raise():
    with pytest.raises(PlatformError) as err:
        platform(Opener((403, {"error": {"code": "FORBIDDEN"}}))).put_source_facts("a", {"x": 1})
    assert err.value.status == 403 and err.value.code == "FORBIDDEN"


def test_the_sync_report_goes_to_the_connectors_own_route():
    opener = Opener((200, {"data": {}}))
    platform(opener).report_sync(
        "s1", status="running", stats={"errors": 1}, failures=[{"key": "k", "reason": "r"}]
    )
    request = opener.requests[0]
    assert request.full_url.endswith("/connectors/c-1/sync/s1/report")
    assert json.loads(request.data) == {
        "status": "running",
        "stats": {"errors": 1},
        "failures": [{"key": "k", "reason": "r"}],
    }


def resolved(provider="box"):
    return (
        200,
        {"data": {"provider": provider, "secretArn": "arn:secret", "versionStage": "AWSCURRENT"}},
    )


def test_the_token_is_read_once_then_again_after_a_401():
    secrets = Secrets({"accessToken": "tok"})
    opener = Opener(resolved(), resolved())
    p = platform(opener, secrets)
    assert p.box_token("int-1") == "tok" and p.box_token("int-1") == "tok"
    assert secrets.reads == 1
    p.forget_token("int-1")
    assert p.box_token("int-1") == "tok" and secrets.reads == 2


def test_a_wrong_provider_or_an_empty_sign_in_is_refused():
    with pytest.raises(PlatformError):
        platform(Opener(resolved("tams")), Secrets({})).box_token("i")
    with pytest.raises(NotSignedIn):
        platform(Opener(resolved()), Secrets({"clientId": "x"})).box_token("i")
    with pytest.raises(PlatformError) as err:
        platform(
            Opener(resolved()), SimpleNamespace(get_secret_value=lambda **k: {"SecretString": "{"})
        ).box_token("i")
    assert "tok" not in str(err.value)


def test_unreachable_platform_raises():
    def down(request, timeout=None):
        raise urllib.error.URLError("no route")

    with pytest.raises(PlatformError):
        platform(down).find_asset("s", "k")


# ----------------------------------------------------------------------------- entry points


@pytest.fixture
def lambda_env(monkeypatch, table, box, platform_):
    env = {
        "CONNECTORS_TABLE": "connectors",
        "CONNECTOR_STATE_PK": PK,
        "CONNECTOR_CONFIG": world.CONFIG,
        "CONNECTOR_ID": "c-1",
        "COPY_QUEUE_URL": "https://sqs.test/copy",
        "LANDING_BUCKET": world.BUCKET,
        "PLATFORM_API_BASE_URL": BASE,
        "TENANT_ID": "t-1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    import copy_handler
    import handler

    monkeypatch.setattr(handler, "_WORKER", None)
    monkeypatch.setattr(handler, "from_environment", lambda: platform_)
    monkeypatch.setattr(copy_handler, "from_environment", lambda: platform_)
    monkeypatch.setattr(handler, "make_client", lambda p, s: box)
    return env


@pytest.fixture
def platform_():
    return world.RecordingPlatform()


def context():
    return SimpleNamespace(
        get_remaining_time_in_millis=lambda: 900_000,
        invoked_function_arn="arn:fn",
        aws_request_id="r",
    )


def test_the_worker_entry_point_answers_the_envelope(lambda_env, table):
    import handler

    answer = handler.handler({"action": "tick"}, context())
    assert answer == {"ok": True, "result": {"watched": 0}}
    bad = handler.handler({"action": "nope"}, context())
    assert bad["ok"] is False and bad["error"]["code"] == "UNKNOWN_ACTION"
    assert handler.handler("x", context())["error"]["status"] == 400


def test_the_worker_entry_point_hands_hooks_batches_to_hooks(lambda_env, table, box):
    import handler

    answer = handler.handler({"Records": [hint(source_id="1", source_type="x")]}, context())
    assert answer == {"batchItemFailures": []}


def test_the_copy_entry_point_does_not_read_the_old_target_variables(
    lambda_env, table, monkeypatch
):
    import copy_handler

    # The old copy target's variables are not a way to name the bucket any more.
    monkeypatch.delenv("LANDING_BUCKET")
    monkeypatch.setenv("COPY_TARGET_BUCKET", world.BUCKET)
    with pytest.raises(KeyError):
        copy_handler.handler({"Records": []}, context())


def test_the_copy_entry_point_copies_a_queued_file(lambda_env, table, box, platform_):
    import copy_handler
    from state import Rows

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=world.BUCKET)
    box.add_folder("10", "M")
    box.add_file("100", "a.mov", "10", content=b"bytes")
    world.watch(table, "10")
    Rows(table, PK).update_file(
        "100", {"status": "queued", "key": f"{world.PREFIX}100/a.mov", "source_ref": "10"}
    )
    message = {"fileId": "100", "versionId": "v1", "key": f"{world.PREFIX}100/a.mov", "attempt": 0}
    event = {"Records": [{"body": json.dumps(message)}, {"body": "garbage"}]}
    assert copy_handler.handler(event, context()) == {"outcomes": ["done"]}
    assert s3.get_object(Bucket=world.BUCKET, Key=message["key"])["Body"].read() == b"bytes"
