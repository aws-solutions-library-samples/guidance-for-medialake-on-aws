"""The worker's side of the hooks-queue message contract
(``contracts/webhooks/connector-notification.schema.json``) and of the TAMS event
contracts (``contracts/events/tams-*.schema.json``): every message it enqueues is valid,
every valid example is one the translator reads, and every event it publishes validates
(the recording publisher checks each one against its schema)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import translator
from handler import answer
from jsonschema import Draft202012Validator, FormatChecker
from shared_utilities.tams import rendition_fixtures as rf
from state import WebhookRow
from tams_events import DETAIL_TYPES

from tests._hooks import make_hooked, put_row
from tests._live import SCHEMA_OF, Publisher, muxed, registered, watch

#: Copies of contracts/webhooks/connector-notification.schema.json and its valid fixture,
#: kept beside the tests because a connector package is built and tested on its own,
#: without the repository beside it (CodeBuild stages only this version directory). The
#: contracts suite fails if a copy differs from its original.
CONTRACT = Path(__file__).resolve().parent / "contract"
SCHEMA = json.loads((CONTRACT / "connector-notification.schema.json").read_text())
VALID = json.loads((CONTRACT / "connector-notification.valid.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


@pytest.mark.parametrize("example", VALID["examples"], ids=lambda e: e["name"])
def test_the_translator_reads_every_valid_example(example):
    message = translator.parse(
        {"messageId": "m", "receiptHandle": "r", "body": json.dumps(example["message"])}
    )
    assert message is not None and message.kind == example["message"]["kind"]


def test_every_message_the_worker_enqueues_is_valid(make_worker, table, clock):
    clock.now = rf.NOW
    store, _ = muxed()
    hooked = make_hooked(make_worker, table, store, publisher=Publisher())
    put_row(table, WebhookRow(webhook_id="wh-1", state="active"))
    watch(table, rf.W)
    registered(table, rf.W)

    hooked.worker._lambda = type("L", (), {"invoke": lambda self, **kw: {"StatusCode": 202}})()
    answer(hooked.worker, {"action": "tick"})
    answer(hooked.worker, {"action": "webhook_rotate", "requestId": "req-rotate"})
    answer(hooked.worker, {"action": "webhook_pause"})
    answer(hooked.worker, {"action": "webhook_resume"})

    messages = hooked.messages()
    assert {m["body"]["kind"] for m in messages} == {"check", "rotate", "pause", "resume"}
    for message in messages:
        VALIDATOR.validate(message["body"])
        # Never a key, header, URL or raw body on a message.
        assert set(message["body"]) <= {"v", "kind", "requestId"}


def test_every_event_type_the_worker_publishes_has_a_schema_copy():
    assert set(DETAIL_TYPES) == set(SCHEMA_OF)
