"""Conformance tests for the Google and Azure connector hooks-queue message contracts."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
WEBHOOKS_DIR = CONTRACTS_DIR / "webhooks"
CONSUMER_MANIFEST = CONTRACTS_DIR / "consumers.json"

#: contract -> (schema file, kind, event types, consumer id, consumes flag, test file)
CONTRACTS = {
    "gcs": (
        "gcs-notification",
        "gcs.notification",
        {"OBJECT_FINALIZE", "OBJECT_DELETE", "OBJECT_ARCHIVE", "OBJECT_METADATA_UPDATE"},
        "gcs-notification-contract",
        "gcsNotification",
    ),
    "azure": (
        "azure-notification",
        "azure.notification",
        {"Microsoft.Storage.BlobCreated", "Microsoft.Storage.BlobDeleted"},
        "azure-notification-contract",
        "azureNotification",
    ),
}


def _load(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator(stem: str) -> Draft202012Validator:
    schema = _load(WEBHOOKS_DIR / f"{stem}.schema.json")
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _walk(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _examples(stem: str, which: str) -> list[dict]:
    return _load(WEBHOOKS_DIR / "fixtures" / f"{stem}.{which}.json")["examples"]


CASES = [
    pytest.param(stem, example, id=f"{stem}:{example['name']}")
    for stem, *_ in CONTRACTS.values()
    for example in _examples(stem, "valid")
]
INVALID_CASES = [
    pytest.param(stem, example, id=f"{stem}:{example['name']}")
    for stem, *_ in CONTRACTS.values()
    for example in _examples(stem, "invalid")
]


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_the_schema_is_draft_2020_12_and_open_content(name):
    stem, *_ = CONTRACTS[name]
    path = WEBHOOKS_DIR / f"{stem}.schema.json"
    schema = _load(path)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"].endswith(f"/webhooks/{stem}.schema.json")
    text = path.read_text(encoding="utf-8")
    for forbidden in ("$dynamicRef", "$dynamicAnchor", "$vocabulary"):
        assert forbidden not in text
    for node in _walk(schema):
        assert node.get("additionalProperties") is not False
        assert node.get("unevaluatedProperties") is not False


@pytest.mark.parametrize(("stem", "example"), CASES)
def test_every_valid_example_passes(stem, example):
    errors = list(_validator(stem).iter_errors(example["message"]))
    assert not errors, errors
    assert any(key.startswith("x_") for key in example["message"]), "locks in open content"


@pytest.mark.parametrize(("stem", "example"), INVALID_CASES)
def test_every_invalid_example_is_refused(stem, example):
    assert not _validator(stem).is_valid(example["message"]), example["why"]


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_the_examples_cover_every_event_type(name):
    stem, kind, event_types, *_ = CONTRACTS[name]
    seen = {example["message"]["hint"]["eventType"] for example in _examples(stem, "valid")}
    assert seen == event_types
    schema = _load(WEBHOOKS_DIR / f"{stem}.schema.json")
    assert set(schema["properties"]["hint"]["properties"]["eventType"]["enum"]) == event_types
    assert schema["properties"]["kind"]["const"] == kind


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_no_message_carries_a_key_token_header_or_body(name):
    stem, *_ = CONTRACTS[name]
    schema = _load(WEBHOOKS_DIR / f"{stem}.schema.json")
    names = {field.lower() for node in _walk(schema) for field in node.get("properties", {})}
    for fragment in ("key", "secret", "token", "signature", "header", "body", "password", "data"):
        assert not any(fragment in field for field in names), fragment


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_the_contract_is_registered_and_watched(name):
    _stem, _kind, _types, consumer_id, flag = CONTRACTS[name]
    manifest = _load(CONSUMER_MANIFEST)
    assert "contracts/webhooks/**" in manifest["watch"]
    consumer = next(item for item in manifest["consumers"] if item["id"] == consumer_id)
    assert consumer["consumes"].get(flag) is True
    assert "tests/test_object_store_notifications.py" in consumer["conformance"]["command"]
