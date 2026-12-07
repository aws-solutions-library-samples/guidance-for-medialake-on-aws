"""Conformance tests for the shared TAMS protocol, models, and fake."""

from __future__ import annotations

import json
from datetime import datetime
from inspect import Parameter, signature
from pathlib import Path

import pytest
from shared_utilities.tams import (
    FakeTamsClient,
    TamsClient,
    TamsFlow,
    TamsSegment,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
    TamsWebhook,
    TamsWebhookConfig,
    TamsWebhookError,
    TamsWebhookEvent,
    TamsWebhookStatus,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "tams-client.json"
REPO_ROOT = Path(__file__).resolve().parents[3]
CONSUMERS_PATH = REPO_ROOT / "contracts" / "consumers.json"


def _fixture() -> dict:
    with FIXTURE_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _source(data: dict) -> TamsSource:
    return TamsSource(
        id=data["id"],
        format=data["format"],
        label=data.get("label"),
        collected_by=tuple(data.get("collected_by", ())),
        tags=data.get("tags", {}),
    )


def _flow(data: dict) -> TamsFlow:
    return TamsFlow(
        id=data["id"],
        source_id=data["source_id"],
        format=data["format"],
        container=data.get("container"),
        created=_datetime(data.get("created")),
        segments_updated=_datetime(data.get("segments_updated")),
        tags=data.get("tags", {}),
    )


def _segment(data: dict) -> TamsSegment:
    return TamsSegment(
        flow_id=data["flow_id"],
        object_id=data["object_id"],
        timerange=TamsTimeRange.parse(data["timerange"]),
        media_url=data["media_url"],
        ts_offset=TamsTimestamp.parse(data.get("ts_offset", "0:0")),
        last_duration=(
            TamsTimestamp.parse(data["last_duration"]) if data.get("last_duration") else None
        ),
    )


def _webhook_config(data: dict) -> TamsWebhookConfig:
    return TamsWebhookConfig(
        url=data["url"],
        events=tuple(TamsWebhookEvent(value) for value in data["events"]),
        source_ids=tuple(data["source_ids"]) if data.get("source_ids") is not None else None,
        flow_ids=tuple(data["flow_ids"]) if data.get("flow_ids") is not None else None,
        source_collected_by_ids=(
            tuple(data["source_collected_by_ids"])
            if data.get("source_collected_by_ids") is not None
            else None
        ),
        flow_collected_by_ids=(
            tuple(data["flow_collected_by_ids"])
            if data.get("flow_collected_by_ids") is not None
            else None
        ),
        accept_get_urls=(
            tuple(data["accept_get_urls"]) if data.get("accept_get_urls") is not None else None
        ),
        accept_storage_ids=(
            tuple(data["accept_storage_ids"])
            if data.get("accept_storage_ids") is not None
            else None
        ),
        presigned=data.get("presigned"),
        verbose_storage=data.get("verbose_storage"),
        include_object_timerange=data.get("include_object_timerange"),
        api_key_name=data.get("api_key_name"),
        status=TamsWebhookStatus(data.get("status", "created")),
        tags=data.get("tags", {}),
    )


def _client() -> tuple[FakeTamsClient, dict]:
    fixture = _fixture()
    client = FakeTamsClient(
        sources=(_source(item) for item in fixture["sources"]),
        flows=(_flow(item) for item in fixture["flows"]),
        segments=(_segment(item) for item in fixture["segments"]),
        id_factory=lambda: "55555555-5555-4555-8555-555555555555",
    )
    return client, fixture


@pytest.mark.parametrize(
    "value,total_nanoseconds",
    (
        ("0:0", 0),
        ("1:40000000", 1_040_000_000),
        ("1694429247:0", 1_694_429_247_000_000_000),
        ("-1:500000000", -1_500_000_000),
        ("-0:500000000", -500_000_000),
    ),
)
def test_timestamp_round_trips(value: str, total_nanoseconds: int):
    timestamp = TamsTimestamp.parse(value)

    assert timestamp.total_nanoseconds == total_nanoseconds
    assert TamsTimestamp.parse(str(timestamp)) == timestamp


@pytest.mark.parametrize("value", ("", "1", "01:0", "1:00", "1:1000000000", "x:0"))
def test_timestamp_rejects_noncanonical_values(value: str):
    with pytest.raises(ValueError, match="invalid TAMS timestamp"):
        TamsTimestamp.parse(value)


def test_bounded_time_range_is_half_open():
    first = TamsTimeRange.parse("[10:0_20:0)")
    touching = TamsTimeRange.parse("[20:0_30:0)")
    overlapping = TamsTimeRange.parse("[19:999999999_30:0)")

    assert str(first) == "[10:0_20:0)"
    assert not first.overlaps(touching)
    assert first.overlaps(overlapping)


@pytest.mark.parametrize(
    "value,canonical",
    (
        ("[0:0_10:0)", "[0:0_10:0)"),
        ("(5:0_", "(5:0_"),
        ("_10:0)", "_10:0)"),
        ("_", "_"),
        ("()", "()"),
        ("[5:0]", "[5:0]"),
        ("[1:0_2:0]", "[1:0_2:0]"),
        ("(1:0_2:0]", "(1:0_2:0]"),
        ("1:0_2:0", "[1:0_2:0]"),
        ("[1:0_2:0", "[1:0_2:0]"),
        ("1:0_2:0)", "[1:0_2:0)"),
        ("(_2:0]", "_2:0]"),
        ("[1:0_)", "[1:0_"),
        ("1:0", "[1:0]"),
        ("[1:0", "[1:0]"),
        ("1:0]", "[1:0]"),
        ("[-0:1_2:0)", "[-0:1_2:0)"),
    ),
)
def test_time_range_supports_every_tams_shape(value: str, canonical: str):
    timerange = TamsTimeRange.parse(value)

    assert str(timerange) == canonical
    assert TamsTimeRange.parse(str(timerange)) == timerange


@pytest.mark.parametrize(
    "value",
    (
        "",
        "[",
        "[]",
        "(1:0)",
        "[1:0_2:0)junk",
        "01:0_2:0",
    ),
)
def test_time_range_rejects_values_outside_the_tams_syntax(value: str):
    with pytest.raises(ValueError, match="invalid TAMS time range"):
        TamsTimeRange.parse(value)


def test_time_range_overlap_respects_open_bounds_and_inclusivity():
    instant = TamsTimeRange.parse("[10:0]")

    assert TamsTimeRange.parse("_10:0]").overlaps(instant)
    assert not TamsTimeRange.parse("_10:0)").overlaps(instant)
    assert TamsTimeRange.parse("[10:0_").overlaps(instant)
    assert not TamsTimeRange.parse("(10:0_").overlaps(instant)
    assert not TamsTimeRange.never().overlaps(TamsTimeRange.eternity())


def test_frozen_models_are_hashable_and_tags_stay_in_equality():
    fixture = _fixture()
    source = _source(fixture["sources"][0])
    flow = _flow(fixture["flows"][0])
    config = TamsWebhookConfig(
        url="https://example.invalid/hook",
        events=(TamsWebhookEvent.SEGMENTS_ADDED,),
        tags={"env": "test"},
    )
    webhook = TamsWebhook(id=fixture["sources"][0]["id"], config=config, status=config.status)

    # Frozen models must survive set and dict-key use; tag mappings are read-only
    # and unhashable, so they are excluded from the generated hash.
    assert len({source, flow, config, webhook, _source(fixture["sources"][0])}) == 4

    tagged = TamsSource(id=source.id, format=source.format, tags={"env": "test"})
    retagged = TamsSource(id=source.id, format=source.format, tags={"env": "prod"})
    assert tagged != retagged
    assert tagged == TamsSource(id=source.id, format=source.format, tags={"env": "test"})
    assert hash(tagged) == hash(retagged)


def test_fake_implements_protocol_and_filters_flows_by_source():
    client, fixture = _client()
    source_id = fixture["sources"][0]["id"]

    assert isinstance(client, TamsClient)
    assert [source.id for source in client.list_sources()] == [
        item["id"] for item in fixture["sources"]
    ]
    assert [flow.id for flow in client.list_flows(source_id=source_id)] == [
        fixture["flows"][0]["id"]
    ]


def test_protocol_method_surface_is_pinned():
    expected = {
        "list_sources": ("self",),
        "list_sources_page": ("self", "limit", "page", "label"),
        "get_source": ("self", "source_id"),
        "list_flows": ("self", "source_id", "collected_by_ids"),
        "get_flow_collection": ("self", "flow_id"),
        "get_flow": ("self", "flow_id", "include_timerange"),
        "list_flow_definitions": ("self", "source_id"),
        "get_segments": ("self", "flow_id", "timerange", "reverse_order"),
        "get_latest_segment": ("self", "flow_id"),
        "get_first_segment": ("self", "flow_id"),
        "list_webhooks": ("self",),
        "get_webhook": ("self", "webhook_id"),
        "create_webhook": ("self", "config", "api_key_value"),
        "update_webhook": ("self", "webhook_id", "config", "api_key_value", "tags"),
        "delete_webhook": ("self", "webhook_id"),
    }

    for method_name, parameter_names in expected.items():
        parameters = signature(getattr(TamsClient, method_name)).parameters
        assert tuple(parameters) == parameter_names
    assert signature(TamsClient.get_segments).parameters["timerange"].kind is Parameter.KEYWORD_ONLY
    assert (
        signature(TamsClient.get_flow).parameters["include_timerange"].kind
        is Parameter.KEYWORD_ONLY
    )
    assert (
        signature(TamsClient.list_flow_definitions).parameters["source_id"].kind
        is Parameter.KEYWORD_ONLY
    )


def test_interface_has_runnable_change_control_registration():
    with CONSUMERS_PATH.open(encoding="utf-8") as handle:
        manifest = json.load(handle)

    consumer = next(item for item in manifest["consumers"] if item["id"] == "tams-client-interface")
    assert "layers/shared-utilities/python/shared_utilities/tams/**" in manifest["watch"]
    assert consumer["path"] == "layers/shared-utilities/python/shared_utilities/tams"
    assert "tests/test_tams_client.py" in consumer["conformance"]["command"]


def test_fake_returns_complete_overlapping_range_in_requested_order():
    client, fixture = _client()
    flow_id = fixture["flows"][0]["id"]
    requested = TamsTimeRange.parse("[1787148003:0_1787148015:0)")

    forward = client.get_segments(flow_id, timerange=requested)
    reverse = client.get_segments(flow_id, timerange=requested, reverse_order=True)

    assert [segment.object_id for segment in forward] == [
        "segment-000",
        "segment-001",
        "segment-002",
    ]
    assert reverse == tuple(reversed(forward))


def test_fake_accepts_an_open_ended_reconciliation_query():
    client, fixture = _client()
    flow_id = fixture["flows"][0]["id"]

    segments = client.get_segments(
        flow_id,
        timerange=TamsTimeRange.from_start(TamsTimestamp.parse("1787148006:0")),
    )

    assert [segment.object_id for segment in segments] == [
        "segment-001",
        "segment-002",
    ]
    assert str(client.calls[-1].timerange) == "[1787148006:0_"


def test_segment_preserves_instantaneous_and_inclusive_object_ranges():
    segment = TamsSegment(
        flow_id="33333333-3333-4333-8333-333333333333",
        object_id="instant",
        timerange=TamsTimeRange.parse("[10:0]"),
        media_url="https://media.example.test/instant",
        object_timerange=TamsTimeRange.parse("[0:0_1:0]"),
    )

    assert segment.timerange.instantaneous
    assert str(segment.object_timerange) == "[0:0_1:0]"


@pytest.mark.parametrize(
    "timerange",
    (
        TamsTimeRange.parse("[10:0_"),
        TamsTimeRange.never(),
        TamsTimeRange.parse("(10:0_20:0]"),
    ),
)
def test_segment_rejects_generic_ranges_that_cannot_contain_media(
    timerange: TamsTimeRange,
):
    with pytest.raises(ValueError, match="Flow Segment timerange"):
        TamsSegment(
            flow_id="33333333-3333-4333-8333-333333333333",
            object_id="invalid-range",
            timerange=timerange,
            media_url="https://media.example.test/invalid-range",
        )


def test_normalized_segment_exposes_only_the_selected_opaque_url():
    client, fixture = _client()
    flow_id = fixture["flows"][0]["id"]

    segment = client.get_segments(
        flow_id,
        timerange=TamsTimeRange.parse("[1787148000:0_1787148006:0)"),
    )[0]

    assert segment.media_url == fixture["segments"][0]["media_url"]
    assert segment.ts_offset == TamsTimestamp.parse("1787148000:0")
    assert segment.last_duration == TamsTimestamp.parse("0:40000000")
    assert segment.media_url not in repr(segment)
    assert not hasattr(segment, "get_urls")
    assert not hasattr(segment, "storage_id")
    assert not hasattr(segment, "label")


def test_models_normalize_ids_and_freeze_tags():
    source = TamsSource(
        id="AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
        format="urn:x-nmos:format:multi",
        tags={"roles": ["channel", "live"]},
    )

    assert source.id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert source.tags["roles"] == ("channel", "live")
    with pytest.raises(TypeError):
        source.tags["new"] = "value"  # type: ignore[index]


def test_fake_webhook_crud_never_retains_secret():
    client, fixture = _client()
    config = _webhook_config(fixture["webhook"])
    secret = "do-not-store-this-value"

    created = client.create_webhook(config, api_key_value=secret)
    disabled = TamsWebhookConfig(
        url=config.url,
        events=config.events,
        source_ids=config.source_ids,
        source_collected_by_ids=config.source_collected_by_ids,
        flow_collected_by_ids=config.flow_collected_by_ids,
        accept_get_urls=config.accept_get_urls,
        accept_storage_ids=config.accept_storage_ids,
        presigned=config.presigned,
        verbose_storage=config.verbose_storage,
        include_object_timerange=config.include_object_timerange,
        api_key_name=config.api_key_name,
        status=TamsWebhookStatus.DISABLED,
        tags=config.tags,
    )
    updated = client.update_webhook(created.id, disabled, api_key_value=secret, tags=config.tags)

    assert created.id == "55555555-5555-4555-8555-555555555555"
    assert updated.status is TamsWebhookStatus.DISABLED
    assert updated.config.presigned is True
    assert updated.config.include_object_timerange is True
    assert client.list_webhooks() == (updated,)
    assert secret not in repr(client)
    assert secret not in repr(client.calls)

    client.delete_webhook(created.id)
    assert client.list_webhooks() == ()


def test_webhook_config_requires_https_and_writable_status():
    fixture = _fixture()["webhook"]

    with pytest.raises(ValueError, match="https"):
        _webhook_config({**fixture, "url": "http://localhost/events"})
    with pytest.raises(ValueError, match="embedded credentials"):
        _webhook_config({**fixture, "url": "https://user:password@example.test/events"})
    with pytest.raises(ValueError, match="created or disabled"):
        _webhook_config({**fixture, "status": "error"})


def test_webhook_config_preserves_omitted_and_empty_filters():
    minimal = TamsWebhookConfig(
        url="https://medialake.example.test/tams/events",
        events=(),
    )
    explicit_empty = TamsWebhookConfig(
        url=minimal.url,
        events=(),
        source_ids=(),
        flow_ids=(),
        accept_get_urls=(),
        accept_storage_ids=(),
    )

    assert minimal.source_ids is None
    assert minimal.accept_get_urls is None
    assert explicit_empty.source_ids == ()
    assert explicit_empty.accept_get_urls == ()


def test_webhook_preserves_structured_error():
    _client_instance, fixture = _client()
    config = _webhook_config(fixture["webhook"])
    error = TamsWebhookError(
        type="delivery_failed",
        summary="Endpoint rejected the event",
        time=datetime.fromisoformat("2026-08-19T14:03:08+00:00"),
        traceback=("POST returned 500",),
    )

    webhook = TamsWebhook(
        id="55555555-5555-4555-8555-555555555555",
        config=config,
        status=TamsWebhookStatus.ERROR,
        error=error,
    )

    assert webhook.error == error
