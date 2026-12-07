"""Store webhooks through the shared TAMS client: the read by id, the full-replace ``PUT``
and the fake store's rules (live-source)."""

from __future__ import annotations

import json
from collections import deque
from datetime import UTC, datetime
from typing import Any

import pytest
from shared_utilities.http_client import HttpResponse
from shared_utilities.http_exceptions import HttpClientError, HttpNotFoundError
from shared_utilities.tams import (
    FakeTamsClient,
    StaticTokenProvider,
    TamsHttpClient,
    TamsHttpClientConfig,
    TamsWebhookConfig,
    TamsWebhookError,
    TamsWebhookEvent,
    TamsWebhookStatus,
    webhook_update_config,
)

WEBHOOK_ID = "55555555-5555-4555-8555-555555555555"
OTHER_ID = "66666666-6666-4666-8666-666666666666"
SOURCE = "11111111-1111-4111-8111-111111111111"
COMPONENT = "22222222-2222-4222-8222-222222222222"
FLOW = "33333333-3333-4333-8333-333333333333"
PROXY_FLOW = "44444444-4444-4444-8444-444444444444"
COLLECTOR = "77777777-7777-4777-8777-777777777777"
KEY = "the-current-webhook-key"
TAGS = {
    "medialake.deployment": "ml-dev",
    "medialake.tenant_id": "default",
    "medialake.connector_id": "conn-1",
    "medialake.role": "connector-webhook",
}
SUBSCRIBED = (
    TamsWebhookEvent.SEGMENTS_ADDED,
    TamsWebhookEvent.SEGMENTS_DELETED,
    TamsWebhookEvent.FLOWS_UPDATED,
    TamsWebhookEvent.FLOWS_DELETED,
    TamsWebhookEvent.SOURCES_UPDATED,
    TamsWebhookEvent.SOURCES_DELETED,
)


def _config(**overrides: Any) -> TamsWebhookConfig:
    values: dict[str, Any] = {
        "url": "https://hooks.example.test/v1/hooks/whk_1",
        "events": SUBSCRIBED,
        "source_ids": (SOURCE, COMPONENT),
        "flow_ids": (FLOW,),
        "accept_get_urls": (),
        "api_key_name": "x-api-key",
        "tags": TAGS,
    }
    values.update(overrides)
    return TamsWebhookConfig(**values)


def _ids() -> Any:
    ids = deque([WEBHOOK_ID, OTHER_ID])
    return lambda: ids.popleft()


def _fake() -> FakeTamsClient:
    return FakeTamsClient(id_factory=_ids())


# -- the HTTP client ---------------------------------------------------------------


def _response(payload: Any = None, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status_code=status,
        headers={},
        body="" if payload is None else json.dumps(payload),
        elapsed_ms=1,
        attempts=1,
    )


class _Scripted:
    def __init__(self, *responses: HttpResponse | Exception) -> None:
        self.responses = deque(responses)
        self.requests: list[tuple[str, str, Any]] = []

    def request(self, method: str, path: str, *, json_body: Any = None, **_: Any) -> HttpResponse:
        self.requests.append((method, path, json_body))
        result = self.responses.popleft()
        if isinstance(result, Exception):
            raise result
        return result


def _http(*responses: HttpResponse | Exception) -> tuple[TamsHttpClient, _Scripted]:
    scripted = _Scripted(*responses)
    client = TamsHttpClient(
        TamsHttpClientConfig(
            endpoint="https://tams.example.test/Prod",
            token_url="https://auth.example.test/oauth2/token",
            client_id="client",
            client_secret="secret",
            scope="tams-api/read tams-api/write",
        ),
        http_client=scripted,  # type: ignore[arg-type]
        token_provider=StaticTokenProvider("token"),
    )
    return client, scripted


def _stored(**overrides: Any) -> dict[str, Any]:
    body = {
        "id": WEBHOOK_ID,
        "url": "https://hooks.example.test/v1/hooks/whk_1",
        "events": [event.value for event in SUBSCRIBED],
        "source_ids": [SOURCE, COMPONENT],
        "flow_ids": [FLOW],
        "accept_get_urls": [],
        "api_key_name": "x-api-key",
        "status": "started",
        "tags": TAGS,
    }
    body.update(overrides)
    return body


def test_get_webhook_reads_one_by_id():
    client, scripted = _http(_response(_stored()))

    webhook = client.get_webhook(WEBHOOK_ID)

    assert scripted.requests == [("GET", f"/service/webhooks/{WEBHOOK_ID}", None)]
    assert webhook is not None
    assert webhook.status is TamsWebhookStatus.STARTED
    assert webhook.config.flow_ids == (FLOW,)
    assert webhook.config.accept_get_urls == ()
    assert dict(webhook.config.tags) == TAGS


def test_get_webhook_answers_none_for_a_missing_webhook():
    missing = HttpNotFoundError("not found", endpoint="x", service_name="tams-api")
    client, _ = _http(missing)

    assert client.get_webhook(WEBHOOK_ID) is None


def test_update_webhook_always_sends_the_key_and_the_tags():
    client, scripted = _http(_response(_stored(status="created")))

    client.update_webhook(WEBHOOK_ID, _config(tags={}), api_key_value=KEY, tags=TAGS)

    method, path, body = scripted.requests[0]
    assert (method, path) == ("PUT", f"/service/webhooks/{WEBHOOK_ID}")
    assert body["api_key_value"] == KEY
    assert body["tags"] == TAGS
    assert body["accept_get_urls"] == []
    assert body["id"] == WEBHOOK_ID


def test_update_webhook_cannot_be_called_without_the_key_or_the_tags():
    client, scripted = _http()

    with pytest.raises(TypeError):
        client.update_webhook(WEBHOOK_ID, _config(), tags=TAGS)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        client.update_webhook(WEBHOOK_ID, _config(), api_key_value=KEY)  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="api_key_value"):
        client.update_webhook(WEBHOOK_ID, _config(), api_key_value="", tags=TAGS)
    with pytest.raises(ValueError, match="tags"):
        client.update_webhook(WEBHOOK_ID, _config(tags={}), api_key_value=KEY, tags={})
    assert scripted.requests == []


def test_update_webhook_refuses_config_tags_that_differ_from_its_tags():
    with pytest.raises(ValueError, match="differ"):
        webhook_update_config(_config(tags={"other": "x"}), api_key_value=KEY, tags=TAGS)


# -- the fake store's PUT ------------------------------------------------------------


def test_fake_put_without_tags_removes_them():
    fake = _fake()
    created = fake.create_webhook(_config(), api_key_value=KEY)
    document = {"url": _config().url, "events": ["flows/segments_added"], "api_key_value": KEY}

    replaced = fake.put_webhook_document(created.id, document)

    assert dict(replaced.config.tags) == {}
    assert dict(fake.get_webhook(created.id).config.tags) == {}


def test_fake_put_nulls_every_omitted_field_and_drops_an_omitted_key():
    fake = _fake()
    created = fake.create_webhook(_config(presigned=True), api_key_value=KEY)

    replaced = fake.put_webhook_document(
        created.id, {"url": _config().url, "events": ["flows/segments_added"], "tags": TAGS}
    )

    assert replaced.config.source_ids is None
    assert replaced.config.flow_ids is None
    assert replaced.config.accept_get_urls is None
    assert replaced.config.api_key_name is None
    assert replaced.config.presigned is None
    assert not fake.webhook_has_key(created.id)


def test_fake_update_keeps_the_whole_configuration_and_the_new_key():
    fake = _fake()
    created = fake.create_webhook(_config(), api_key_value="old-key")

    updated = fake.update_webhook(created.id, _config(), api_key_value=KEY, tags=TAGS)

    assert updated.config == _config()
    assert updated.config.accept_get_urls == ()
    assert fake.webhook_key_matches(created.id, KEY)
    assert not fake.webhook_key_matches(created.id, "old-key")
    assert KEY not in repr(fake.__dict__)
    assert KEY not in repr(fake.get_webhook(created.id))


def test_fake_refuses_error_to_disabled_and_created_re_enables():
    fake = _fake()
    created = fake.create_webhook(_config(), api_key_value=KEY)
    failure = TamsWebhookError(
        type="delivery_failed", summary="401", time=datetime(2026, 11, 9, tzinfo=UTC)
    )
    fake.set_webhook_status(created.id, TamsWebhookStatus.ERROR, error=failure)
    disabled = _config(status=TamsWebhookStatus.DISABLED)

    with pytest.raises(HttpClientError) as refused:
        fake.update_webhook(created.id, disabled, api_key_value=KEY, tags=TAGS)
    assert refused.value.upstream_status_code == 400
    assert fake.get_webhook(created.id).status is TamsWebhookStatus.ERROR

    enabled = fake.update_webhook(created.id, _config(), api_key_value=KEY, tags=TAGS)
    assert enabled.status is TamsWebhookStatus.CREATED
    assert enabled.error is None

    fake.update_webhook(created.id, disabled, api_key_value=KEY, tags=TAGS)
    again = fake.update_webhook(created.id, _config(), api_key_value=KEY, tags=TAGS)
    assert again.status is TamsWebhookStatus.CREATED


def test_fake_missing_webhook_answers_like_the_store():
    fake = _fake()

    assert fake.get_webhook(WEBHOOK_ID) is None
    with pytest.raises(HttpNotFoundError):
        fake.update_webhook(WEBHOOK_ID, _config(), api_key_value=KEY, tags=TAGS)
    with pytest.raises(HttpNotFoundError):
        fake.delete_webhook(WEBHOOK_ID)


# -- the fake store's matching ---------------------------------------------------------


def _matching(fake: FakeTamsClient, event: str, **resources: Any) -> list[str]:
    return [webhook.id for webhook in fake.matching_webhooks(event, **resources)]


def test_only_created_or_started_webhooks_receive_events():
    fake = _fake()
    created = fake.create_webhook(_config(), api_key_value=KEY)

    for status, receives in (
        (TamsWebhookStatus.CREATED, True),
        (TamsWebhookStatus.STARTED, True),
        (TamsWebhookStatus.DISABLED, False),
        (TamsWebhookStatus.ERROR, False),
    ):
        fake.set_webhook_status(created.id, status)
        assert bool(_matching(fake, "flows/segments_added", flow_id=FLOW, source_id=SOURCE)) is (
            receives
        )


def test_filters_per_resource_type():
    fake = _fake()
    fake.create_webhook(_config(), api_key_value=KEY)

    assert _matching(fake, "flows/segments_added", flow_id=FLOW, source_id=SOURCE) == [WEBHOOK_ID]
    # A proxy Flow of the same Source is outside ``flow_ids``.
    assert _matching(fake, "flows/segments_added", flow_id=PROXY_FLOW, source_id=SOURCE) == []
    # A component Source's flow event carries the component Source.
    assert _matching(fake, "flows/updated", flow_id=FLOW, source_id=COMPONENT) == [WEBHOOK_ID]
    # A Source event carries no Flow, so the Flow filter does not apply.
    assert _matching(fake, "sources/updated", source_id=SOURCE) == [WEBHOOK_ID]
    assert _matching(fake, "sources/deleted", source_id=FLOW) == []
    # An event type that is not subscribed never matches.
    assert _matching(fake, "flows/created", flow_id=FLOW, source_id=SOURCE) == []


def test_unset_filters_receive_every_resource():
    fake = _fake()
    fake.create_webhook(_config(source_ids=None, flow_ids=None), api_key_value=KEY)

    assert _matching(fake, "flows/segments_added", flow_id=PROXY_FLOW, source_id=OTHER_ID) == [
        WEBHOOK_ID
    ]


def test_a_collected_by_filter_excludes_events_without_a_collected_by_resource():
    fake = _fake()
    fake.create_webhook(_config(flow_collected_by_ids=(COLLECTOR,)), api_key_value=KEY)

    assert _matching(fake, "flows/segments_added", flow_id=FLOW, source_id=SOURCE) == []
    assert _matching(
        fake,
        "flows/segments_added",
        flow_id=FLOW,
        source_id=SOURCE,
        flow_collected_by_ids=(COLLECTOR,),
    ) == [WEBHOOK_ID]
