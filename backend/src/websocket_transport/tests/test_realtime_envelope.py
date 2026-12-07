"""Tests for the generic realtime publish envelope (generalized transport)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from transport.authorizer import authorize_subscription, clear_registry
from transport.envelope import (
    MAX_CHANNELS_PER_ENVELOPE,
    EnvelopeMessage,
    coalesce_messages,
    parse_publish_envelope,
)


def _detail(**over) -> dict:
    base = {
        "tenant_id": "t-1",
        "channels": ["connectors:tenant:t-1"],
        "message_type": "connector.queue_stats",
        "payload": {"connector_id": "c-1", "queue_depth": 5},
        "coalesce_key": "c-1",
    }
    base.update(over)
    return base


class TestParsePublishEnvelope:
    def test_parses_one_message_per_channel(self) -> None:
        msgs = parse_publish_envelope(
            _detail(channels=["connectors:tenant:t-1", "connectors:connector:c-1"])
        )
        assert [m.channel for m in msgs] == [
            "connectors:tenant:t-1",
            "connectors:connector:c-1",
        ]
        assert all(m.tenant == "t-1" for m in msgs)
        assert all(m.type == "connector.queue_stats" for m in msgs)
        assert all(m.coalesce_key == "c-1" for m in msgs)

    def test_accepts_camelcase_keys(self) -> None:
        msgs = parse_publish_envelope(
            {
                "tenantId": "t-1",
                "channels": ["connectors:tenant:t-1"],
                "messageType": "x.y",
                "payload": {"a": 1},
                "coalesceKey": "k",
            }
        )
        assert len(msgs) == 1
        assert msgs[0].type == "x.y"
        assert msgs[0].coalesce_key == "k"

    def test_missing_tenant_type_or_channels_yields_empty(self) -> None:
        assert parse_publish_envelope(_detail(tenant_id="")) == []
        assert parse_publish_envelope(_detail(message_type="")) == []
        assert parse_publish_envelope(_detail(channels="not-a-list")) == []

    def test_non_dict_detail_yields_empty(self) -> None:
        # A malformed upstream event with a matching detail-type must be
        # dropped, never raise (one bad record must not fail the SQS batch).
        assert parse_publish_envelope("not-a-dict") == []  # type: ignore[arg-type]
        assert parse_publish_envelope(None) == []  # type: ignore[arg-type]
        assert parse_publish_envelope([_detail()]) == []  # type: ignore[arg-type]

    def test_malformed_channel_skipped_individually(self) -> None:
        msgs = parse_publish_envelope(_detail(channels=["bogus", "connectors:tenant:t-1", 42]))
        assert [m.channel for m in msgs] == ["connectors:tenant:t-1"]

    def test_non_dict_payload_becomes_empty(self) -> None:
        msgs = parse_publish_envelope(_detail(payload="oops"))
        assert msgs[0].payload == {}

    def test_channel_cap_enforced(self) -> None:
        many = [f"connectors:connector:c-{i}" for i in range(MAX_CHANNELS_PER_ENVELOPE + 10)]
        msgs = parse_publish_envelope(_detail(channels=many))
        assert len(msgs) == MAX_CHANNELS_PER_ENVELOPE


class TestCoalesceMessages:
    def _msg(self, key: str | None, depth: int, channel: str = "connectors:tenant:t-1"):
        return EnvelopeMessage(
            tenant="t-1",
            channel=channel,
            type="connector.queue_stats",
            payload={"queue_depth": depth},
            coalesce_key=key,
        )

    def test_latest_wins_per_key(self) -> None:
        out = coalesce_messages([self._msg("c-1", 1), self._msg("c-1", 2), self._msg("c-1", 3)])
        assert len(out) == 1
        assert out[0].payload["queue_depth"] == 3

    def test_distinct_keys_all_survive(self) -> None:
        out = coalesce_messages([self._msg("c-1", 1), self._msg("c-2", 2)])
        assert [m.coalesce_key for m in out] == ["c-1", "c-2"]

    def test_unkeyed_messages_never_collapse(self) -> None:
        out = coalesce_messages([self._msg(None, 1), self._msg(None, 2)])
        assert len(out) == 2

    def test_same_key_different_channel_not_collapsed(self) -> None:
        out = coalesce_messages(
            [self._msg("c-1", 1), self._msg("c-1", 2, channel="connectors:connector:c-1")]
        )
        assert len(out) == 2


class TestGenericTenantScopeAuthorization:
    def setup_method(self) -> None:
        clear_registry()

    def test_tenant_channel_authorized_for_matching_tenant_any_domain(self) -> None:
        # No domain hook registered — the generic tenant-scope rule applies.
        assert authorize_subscription(
            "connectors:tenant:t-1", connection_tenant="t-1", connection_user="u-1"
        )

    def test_tenant_channel_denied_for_other_tenant(self) -> None:
        assert not authorize_subscription(
            "connectors:tenant:t-OTHER", connection_tenant="t-1", connection_user="u-1"
        )

    def test_non_tenant_scope_still_fails_closed_without_hook(self) -> None:
        assert not authorize_subscription(
            "connectors:connector:c-1", connection_tenant="t-1", connection_user="u-1"
        )


class TestGenericFanoutHandler:
    def _sqs_event(self, details: list[dict]) -> dict:
        return {
            "Records": [
                {
                    "messageId": f"m-{index}",
                    "body": json.dumps({"detail-type": "RealtimePublishRequested", "detail": d}),
                }
                for index, d in enumerate(details)
            ]
        }

    def test_burst_coalesces_to_single_send_per_key(self) -> None:
        from ws import fanout_handler as h

        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-1"]
        apigw = MagicMock()

        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            event = self._sqs_event([_detail(payload={"queue_depth": d}) for d in (1, 2, 3)])
            result = h.handler(event, MagicMock())

        assert result == {"batchItemFailures": []}
        assert apigw.post_to_connection.call_count == 1
        sent = json.loads(apigw.post_to_connection.call_args.kwargs["Data"])
        assert sent["queue_depth"] == 3  # latest wins
        assert sent["type"] == "connector.queue_stats"

    def test_payload_not_lens_stripped(self) -> None:
        # The executions asset-lens would strip unknown fields; the envelope
        # path must deliver producer-scoped payloads as-is.
        from ws import fanout_handler as h

        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-1"]
        apigw = MagicMock()

        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            h.handler(
                self._sqs_event([_detail(payload={"dlq_depth": 7, "custom_field": "x"})]),
                MagicMock(),
            )

        sent = json.loads(apigw.post_to_connection.call_args.kwargs["Data"])
        assert sent["dlq_depth"] == 7
        assert sent["custom_field"] == "x"

    def test_payload_type_cannot_override_message_type(self) -> None:
        # A producer that puts its own ``type`` in the payload
        # must NOT be able to override the authoritative envelope message_type
        # used for the wire frame.
        from ws import fanout_handler as h

        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-1"]
        apigw = MagicMock()

        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            h.handler(
                self._sqs_event([_detail(payload={"type": "spoofed", "v": 1})]),
                MagicMock(),
            )

        sent = json.loads(apigw.post_to_connection.call_args.kwargs["Data"])
        assert sent["type"] == "connector.queue_stats"  # envelope type wins
        assert sent["v"] == 1

    def test_stale_connection_cleaned_up(self) -> None:
        from ws import fanout_handler as h

        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-dead", "conn-live"]
        apigw = MagicMock()
        apigw.post_to_connection.side_effect = [Exception("GoneException"), None]

        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            result = h.handler(self._sqs_event([_detail()]), MagicMock())

        # A gone connection is cleaned up, never retried: the record succeeds.
        assert result == {"batchItemFailures": []}
        assert apigw.post_to_connection.call_count == 2
        registry.unsubscribe.assert_called_once_with("t-1", "connectors:tenant:t-1", "conn-dead")

    def test_non_envelope_records_ignored(self) -> None:
        from ws import fanout_handler as h

        registry = MagicMock()
        apigw = MagicMock()
        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            event = {
                "Records": [
                    {"body": json.dumps({"detail-type": "SomethingElse", "detail": _detail()})},
                    {"body": "not json"},
                ]
            }
            result = h.handler(event, MagicMock())
        # Undeliverable by construction, so not retried.
        assert result == {"batchItemFailures": []}
        apigw.post_to_connection.assert_not_called()
        registry.list_channel_connections.assert_not_called()


class TestFanoutReportsFailedRecords:
    """``ReportBatchItemFailures`` is on for this queue, so the handler must name the
    records whose delivery failed. It returned ``{delivered, coalesced}`` and
    swallowed ``ClientError``: Lambda read that as full success and deleted every
    record, so a throttled or failed send was dropped with no retry."""

    def _event(self, details: list[dict]) -> dict:
        return TestGenericFanoutHandler()._sqs_event(details)

    def _run(self, event, *, registry, apigw):
        from ws import fanout_handler as h

        with (
            patch.object(h, "_get_registry", return_value=registry),
            patch.object(h, "_get_apigw", return_value=apigw),
        ):
            return h.handler(event, MagicMock())

    def _throttled(self) -> Exception:
        from botocore.exceptions import ClientError

        return ClientError({"Error": {"Code": "LimitExceededException"}}, "PostToConnection")

    def test_a_transient_send_failure_retries_only_its_record(self) -> None:
        registry = MagicMock()
        registry.list_channel_connections.side_effect = lambda tenant, channel: (
            ["conn-b"] if channel.endswith("t-2") else ["conn-a"]
        )
        apigw = MagicMock()
        apigw.post_to_connection.side_effect = lambda ConnectionId, Data: (  # noqa: N803
            (_ for _ in ()).throw(self._throttled()) if ConnectionId == "conn-b" else None
        )
        event = self._event(
            [
                _detail(coalesce_key=None),
                _detail(tenant_id="t-2", channels=["connectors:tenant:t-2"], coalesce_key=None),
            ]
        )

        result = self._run(event, registry=registry, apigw=apigw)

        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
        registry.unsubscribe.assert_not_called()  # transient: keep the subscription

    def test_a_failed_subscription_lookup_retries_its_record(self) -> None:
        from botocore.exceptions import ClientError

        registry = MagicMock()
        registry.list_channel_connections.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "Query"
        )
        result = self._run(self._event([_detail()]), registry=registry, apigw=MagicMock())
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-0"}]}

    def test_a_coalesced_burst_retries_the_record_that_won(self) -> None:
        """The newest value supersedes the rest, so retrying its record alone is
        enough; the superseded records are acknowledged."""
        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-1"]
        apigw = MagicMock()
        apigw.post_to_connection.side_effect = self._throttled()
        event = self._event([_detail(payload={"queue_depth": d}) for d in (1, 2, 3)])

        result = self._run(event, registry=registry, apigw=apigw)

        assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}

    def test_no_subscribers_is_a_success(self) -> None:
        registry = MagicMock()
        registry.list_channel_connections.return_value = []
        result = self._run(self._event([_detail()]), registry=registry, apigw=MagicMock())
        assert result == {"batchItemFailures": []}

    def test_a_direct_invoke_raises_on_failure_so_the_invoker_retries(self) -> None:
        registry = MagicMock()
        registry.list_channel_connections.return_value = ["conn-1"]
        apigw = MagicMock()
        apigw.post_to_connection.side_effect = self._throttled()
        event = {"detail-type": "RealtimePublishRequested", "detail": _detail()}
        with pytest.raises(RuntimeError, match="Realtime delivery failed"):
            self._run(event, registry=registry, apigw=apigw)
