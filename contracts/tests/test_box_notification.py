"""Conformance tests for the Box connector hooks-queue message contract."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
WEBHOOKS_DIR = CONTRACTS_DIR / "webhooks"
SCHEMA = WEBHOOKS_DIR / "box-notification.schema.json"
VALID = WEBHOOKS_DIR / "fixtures" / "box-notification.valid.json"
INVALID = WEBHOOKS_DIR / "fixtures" / "box-notification.invalid.json"
CONSUMER_MANIFEST = CONTRACTS_DIR / "consumers.json"

TRIGGERS = {
    *(
        f"FILE.{a}"
        for a in ("UPLOADED", "COPIED", "MOVED", "RENAMED", "TRASHED", "DELETED", "RESTORED")
    ),
    *(
        f"FOLDER.{a}"
        for a in ("CREATED", "RENAMED", "MOVED", "TRASHED", "DELETED", "RESTORED", "COPIED")
    ),
    "WEBHOOK.DELETED",
    "NO_ACTIVE_SESSION",
}


def _load(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_load(SCHEMA), format_checker=FormatChecker())


def _walk(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def test_the_schema_is_draft_2020_12_and_open_content():
    schema = _load(SCHEMA)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"].endswith("/webhooks/box-notification.schema.json")
    text = SCHEMA.read_text(encoding="utf-8")
    for forbidden in ("$dynamicRef", "$dynamicAnchor", "$vocabulary"):
        assert forbidden not in text
    for node in _walk(schema):
        assert node.get("additionalProperties") is not False
        assert node.get("unevaluatedProperties") is not False


@pytest.mark.parametrize("example", _load(VALID)["examples"], ids=lambda example: example["name"])
def test_every_valid_example_passes(example):
    errors = list(_validator().iter_errors(example["message"]))
    assert not errors, errors
    assert any(key.startswith("x_") for key in example["message"]), "locks in open content"


@pytest.mark.parametrize("example", _load(INVALID)["examples"], ids=lambda example: example["name"])
def test_every_invalid_example_is_refused(example):
    assert not _validator().is_valid(example["message"]), example["why"]


def test_the_examples_cover_every_trigger():
    triggers = {example["message"]["hint"]["trigger"] for example in _load(VALID)["examples"]}
    assert triggers == TRIGGERS
    assert set(_load(SCHEMA)["properties"]["hint"]["properties"]["trigger"]["enum"]) == TRIGGERS


def test_no_message_carries_a_key_signature_header_url_name_or_body():
    schema = _load(SCHEMA)
    names = {name.lower() for node in _walk(schema) for name in node.get("properties", {})}
    for fragment in (
        "key",
        "secret",
        "token",
        "signature",
        "header",
        "url",
        "body",
        "password",
        "name",
        "path",
        "login",
    ):
        assert not any(fragment in name for name in names), fragment


def test_the_contract_is_registered_and_watched():
    manifest = _load(CONSUMER_MANIFEST)
    assert "contracts/webhooks/**" in manifest["watch"]
    consumer = next(
        item for item in manifest["consumers"] if item["id"] == "box-notification-contract"
    )
    assert consumer["consumes"].get("boxNotification") is True
    assert "tests/test_box_notification.py" in consumer["conformance"]["command"]
