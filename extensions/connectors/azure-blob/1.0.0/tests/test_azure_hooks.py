"""Event Grid notices: which blob a hint names, and whether it asks for a look."""

from __future__ import annotations

import json

import hooks
import pytest

from tests.world import ACCOUNT, CONTAINER, SOURCE, blob_url, hint_record


def parse(record):
    return hooks.parse_hint(json.loads(record["body"]))


def test_a_created_notice_asks_for_a_look_at_the_blob_as_named():
    hint = parse(hint_record("raw/2026/a b/ünï #1.mov", event_id="e1"))
    assert hint.name == "raw/2026/a b/ünï #1.mov"
    assert hint.bucket == SOURCE == f"{ACCOUNT}/{CONTAINER}"
    assert hint.message_id == "e1" and hint.look is True
    assert hint.received_at == "2026-12-19T01:02:04Z"


@pytest.mark.parametrize(
    "name",
    [
        # The four names a real Event Grid sent as written, and Media Lake got wrong.
        "edge/name with spaces.png",
        "edge/hash#percent%plus+and&.png",
        "edge/literal%20not-a-space.png",
        "edge/question?equals=semi;colon.png",
        "edge/ünïcödé-名前.png",
        "a%2Fb/c%2520d.mov",
        "trailing space .mov",
    ],
)
def test_the_name_is_everything_after_the_container_and_nothing_is_decoded(name):
    url = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/{name}"
    assert parse(hint_record(url=url)).name == name


def test_the_account_in_the_host_is_read_in_lower_case():
    url = f"https://{ACCOUNT.upper()}.BLOB.core.windows.net/{CONTAINER}/a.mov"
    hint = parse(hint_record(url=url))
    assert (hint.bucket, hint.name) == (SOURCE, "a.mov")


def test_a_deleted_notice_asks_for_a_look():
    assert parse(hint_record(event_type="Microsoft.Storage.BlobDeleted")).look is True


@pytest.mark.parametrize(
    "event_type",
    ["Microsoft.Storage.BlobRenamed", "Microsoft.Storage.BlobTierChanged", "Other.Thing"],
)
def test_any_other_event_is_an_arrival_that_looks_at_nothing(event_type):
    hint = parse(hint_record(event_type=event_type))
    assert hint is not None and hint.look is False


def test_the_name_is_the_path_after_the_container_with_slashes_kept():
    assert parse(hint_record(url=blob_url("a/b/c d.mov"))).name == "a/b/c d.mov"


@pytest.mark.parametrize(
    "url",
    [
        f"http://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/a.mov",  # not https
        f"https://{ACCOUNT}.dfs.core.windows.net/{CONTAINER}/a.mov",  # not the blob endpoint
        f"https://evil.example/{CONTAINER}/a.mov",
        f"https://x.{ACCOUNT}.blob.core.windows.net/{CONTAINER}/a.mov",  # a nested host
        f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}",  # no blob
        f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/",  # an empty name
        f"https://{ACCOUNT}.blob.core.windows.net/",
        f"https://{ACCOUNT}.blob.core.windows.net/Bad_Container/a.mov",  # no container name
        f"https://{ACCOUNT}.blob.core.windows.net:8443/{CONTAINER}/a.mov",  # a port
        f"https://user@{ACCOUNT}.blob.core.windows.net/{CONTAINER}/a.mov",  # user info
        f"https://evil.example/x.blob.core.windows.net/{CONTAINER}/a.mov",
        "https://.blob.core.windows.net/c/a.mov",
        "not a url",
    ],
)
def test_a_url_that_is_not_a_blob_address_is_not_a_hint(url):
    assert parse(hint_record(url=url)) is None


def test_the_place_of_a_hint_is_its_account_and_its_container():
    other_container = parse(hint_record("a.mov", container="other"))
    other_account = parse(hint_record("a.mov", account="otheraccount"))
    mine = parse(hint_record("a.mov"))
    assert other_container.bucket != mine.bucket and other_account.bucket != mine.bucket


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "gcs.notification"},
        {"kind": None},
        {"hint": None},
        {"hint": "x"},
    ],
)
def test_a_message_of_another_kind_or_shape_is_not_a_hint(change):
    body = json.loads(hint_record()["body"])
    body.update(change)
    assert hooks.parse_hint(body) is None


@pytest.mark.parametrize("field", ["eventType", "url", "eventId"])
@pytest.mark.parametrize("value", ["", None, 7])
def test_a_hint_that_lacks_a_field_is_not_a_hint(field, value):
    body = json.loads(hint_record()["body"])
    body["hint"][field] = value
    assert hooks.parse_hint(body) is None
