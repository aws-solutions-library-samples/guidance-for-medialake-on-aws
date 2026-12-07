"""Conformance tests for the connector hooks-queue message contract."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
WEBHOOKS_DIR = CONTRACTS_DIR / "webhooks"
SCHEMA = WEBHOOKS_DIR / "connector-notification.schema.json"
VALID = WEBHOOKS_DIR / "fixtures" / "connector-notification.valid.json"
INVALID = WEBHOOKS_DIR / "fixtures" / "connector-notification.invalid.json"
CONSUMER_MANIFEST = CONTRACTS_DIR / "consumers.json"

SUBSCRIBED_EVENTS = {
    "flows/created",
    "sources/created",
    "flows/segments_added",
    "flows/segments_deleted",
    "flows/updated",
    "flows/deleted",
    "sources/updated",
    "sources/deleted",
}
KINDS = {"tams.notification", "sweep", "check", "rotate", "pause", "resume"}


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
    assert schema["$id"].endswith("/webhooks/connector-notification.schema.json")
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


def test_the_examples_cover_every_kind_and_every_subscribed_event():
    messages = [example["message"] for example in _load(VALID)["examples"]]
    assert {message["kind"] for message in messages} == KINDS
    events = {m["hint"]["eventType"] for m in messages if m["kind"] == "tams.notification"}
    assert events == SUBSCRIBED_EVENTS
    hint_events = _load(SCHEMA)["$defs"]["notification"]["properties"]["hint"]["properties"]
    assert set(hint_events["eventType"]["enum"]) == SUBSCRIBED_EVENTS


def test_no_message_carries_a_key_header_url_or_body():
    schema = _load(SCHEMA)
    names = {name.lower() for node in _walk(schema) for name in node.get("properties", {})}
    for fragment in ("key", "secret", "token", "header", "url", "body", "password"):
        assert not any(fragment in name for name in names), fragment


def test_the_contract_is_registered_and_watched():
    manifest = _load(CONSUMER_MANIFEST)
    assert "contracts/webhooks/**" in manifest["watch"]
    consumer = next(
        item for item in manifest["consumers"] if item["id"] == "connector-notification-contract"
    )
    assert consumer["consumes"].get("connectorNotification") is True
    assert "tests/test_connector_notification.py" in consumer["conformance"]["command"]


#: A TAMS worker's suite runs without the repository beside it (CodeBuild stages only
#: the connector's version directory), so it validates against copies of the schema and
#: the valid fixture in ``tests/contract``. A version released before the contract last
#: grew keeps the copy it shipped with (released versions are immutable); every later
#: version's copies must stay byte-identical to the originals.
TAMS_VERSIONS = CONTRACTS_DIR.parent / "extensions" / "connectors" / "tams"
#: The last version released with the six-event contract. ``flows/created`` and
#: ``sources/created`` joined it after. Every version since the 1.0.0 release reset carries
#: the whole contract, so none is older than this.
LAST_VERSION_BEFORE_ALL_EVENTS = (0, 0, 0)
COPY_NAMES = {
    SCHEMA: "connector-notification.schema.json",
    VALID: "connector-notification.valid.json",
}


def _versions_with_copies() -> list[tuple[tuple[int, ...], Path]]:
    found = []
    for directory in TAMS_VERSIONS.iterdir():
        copies = directory / "tests" / "contract"
        if directory.is_dir() and (copies / COPY_NAMES[SCHEMA]).is_file():
            found.append((tuple(int(part) for part in directory.name.split(".")), copies))
    return sorted(found)


def test_some_tams_version_carries_the_contract_copies():
    assert _versions_with_copies(), "no TAMS version directory carries tests/contract copies"


def test_every_later_tams_connectors_copy_matches_the_contract():
    for version, copies in _versions_with_copies():
        if version <= LAST_VERSION_BEFORE_ALL_EVENTS:
            continue
        for original, copy_name in COPY_NAMES.items():
            copy = copies / copy_name
            assert copy.read_bytes() == original.read_bytes(), (
                f"{copy} differs from {original}; copy the contract file over it"
            )


def test_a_released_tams_connectors_copy_is_still_accepted_by_the_contract():
    """The contract only grows: what an older worker validates against stays valid."""
    validator = _validator()
    for version, copies in _versions_with_copies():
        if version > LAST_VERSION_BEFORE_ALL_EVENTS:
            continue
        for example in _load(copies / COPY_NAMES[VALID])["examples"]:
            errors = list(validator.iter_errors(example["message"]))
            assert not errors, (version, example["name"], errors)
        copied_events = set(
            _load(copies / COPY_NAMES[SCHEMA])["$defs"]["notification"]["properties"]["hint"][
                "properties"
            ]["eventType"]["enum"]
        )
        assert copied_events <= SUBSCRIBED_EVENTS, (version, copied_events - SUBSCRIBED_EVENTS)


#: The TAMS event schemas a TAMS worker that publishes them (1.0.0 and later) validates
#: its events against, copied into ``tests/contract/events`` for the same reason.
EVENTS_DIR = CONTRACTS_DIR / "events"
FIRST_VERSION_PUBLISHING_EVENTS = (1, 0, 0)


def test_every_tams_event_schema_copy_matches_the_contract():
    checked = 0
    for version, copies in _versions_with_copies():
        if version < FIRST_VERSION_PUBLISHING_EVENTS:
            continue
        events = copies / "events"
        copied = sorted(events.glob("*.schema.json"))
        assert copied, f"{events} carries no event schema copies"
        for copy in copied:
            original = EVENTS_DIR / copy.name
            assert copy.read_bytes() == original.read_bytes(), (
                f"{copy} differs from {original}; copy the contract file over it"
            )
            checked += 1
    assert checked, "no TAMS version publishing events carries event schema copies"
