"""Scheduled connector-liveness probe worker."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

# The handler builds ConnectorResourceNames.from_env() at import time, which
# now REQUIRES both variables (no fallback — see connectors/domain/naming.py).
os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")

from connectors.domain import liveness
from connectors.workers.liveness_probe import handler as probe

NOW = datetime(2026, 7, 8, 12, 0, tzinfo=UTC)


def _client_error(code: str, status: int | None = None) -> ClientError:
    err: dict = {"Error": {"Code": code}}
    if status is not None:
        err["ResponseMetadata"] = {"HTTPStatusCode": status}
    return ClientError(err, "Op")


class TestV2RoutedConnectors:
    """Regression: V2-routed connectors have no classic rule, so the probe
    flagged every one as "EventBridge rule is disabled or missing"."""

    ARNS = (
        "arn:aws:events:us-east-1:111122223333:subscriber/p-dev-connector-c1-rule/a,"
        "arn:aws:events:us-east-1:111122223333:subscriber/p-dev-connector-c1-rule-stats/b"
    )

    def _s3(self):
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = {"EventBridgeConfiguration": {}}
        return s3

    def _connector(self):
        # Settings model: the bucket is a setting (config.bucketName).
        return {
            "connector_id": "c1",
            "config": {"bucketName": "b"},
            "event_bridge_subscriber_arns": self.ARNS,
        }

    def test_running_subscribers_pass_without_a_classic_rule(self):
        events = MagicMock()
        events.describe_rule.side_effect = _client_error("ResourceNotFoundException")
        v2 = MagicMock()
        v2.describe_subscriber.return_value = {"State": "RUNNING"}
        result = probe.verify_connector_config(
            self._connector(), events_client=events, s3_client=self._s3(), v2_client=v2
        )
        assert result.failed is False
        events.describe_rule.assert_not_called()
        assert v2.describe_subscriber.call_count == 2

    def test_a_stopped_subscriber_flags_degraded(self):
        v2 = MagicMock()
        v2.describe_subscriber.side_effect = [{"State": "RUNNING"}, {"State": "STOPPED"}]
        result = probe.verify_connector_config(
            self._connector(), events_client=MagicMock(), s3_client=self._s3(), v2_client=v2
        )
        assert result.failed is True

    def test_a_revoked_subscriber_flags_degraded(self):
        v2 = MagicMock()
        v2.describe_subscriber.return_value = {"State": "RUNNING", "Revoked": True}
        result = probe.verify_connector_config(
            self._connector(), events_client=MagicMock(), s3_client=self._s3(), v2_client=v2
        )
        assert result.failed is True

    def test_a_missing_subscriber_flags_degraded(self):
        v2 = MagicMock()
        v2.describe_subscriber.side_effect = _client_error("ResourceNotFoundException")
        result = probe.verify_connector_config(
            self._connector(), events_client=MagicMock(), s3_client=self._s3(), v2_client=v2
        )
        assert result.failed is True

    def test_a_transient_error_does_not_false_flag(self):
        v2 = MagicMock()
        v2.describe_subscriber.side_effect = _client_error("ThrottlingException")
        result = probe.verify_connector_config(
            self._connector(), events_client=MagicMock(), s3_client=self._s3(), v2_client=v2
        )
        assert result.failed is False

    def test_a_classic_routed_connector_is_still_checked_on_its_rule(self):
        events = MagicMock()
        events.describe_rule.return_value = {"State": "DISABLED"}
        v2 = MagicMock()
        result = probe.verify_connector_config(
            {"connector_id": "c1", "config": {"bucketName": "b"}},
            events_client=events,
            s3_client=self._s3(),
            v2_client=v2,
        )
        assert result.failed is True
        v2.describe_subscriber.assert_not_called()


class TestConfigVerificationGather:
    def _clients(self, *, rule_state="ENABLED", notif=True, head_ok=True):
        events = MagicMock()
        events.describe_rule.return_value = {"State": rule_state}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = (
            {"EventBridgeConfiguration": {}} if notif else {}
        )
        if not head_ok:
            s3.head_bucket.side_effect = _client_error("AccessDenied", 403)
        return events, s3

    def test_healthy_config_passes(self):
        events, s3 = self._clients()
        result = probe.verify_connector_config(
            {"connector_id": "c1", "config": {"bucketName": "b"}},
            events_client=events,
            s3_client=s3,
        )
        assert result.failed is False

    def test_disabled_rule_flags_degraded(self):
        events, s3 = self._clients(rule_state="DISABLED")
        result = probe.verify_connector_config(
            {"connector_id": "c1", "config": {"bucketName": "b"}},
            events_client=events,
            s3_client=s3,
        )
        assert result.failed is True

    def test_missing_bucket_flags_degraded(self):
        events = MagicMock()
        events.describe_rule.return_value = {"State": "ENABLED"}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = {"EventBridgeConfiguration": {}}
        s3.head_bucket.side_effect = _client_error("NoSuchBucket", 404)
        result = probe.verify_connector_config(
            {"connector_id": "c1", "config": {"bucketName": "b"}},
            events_client=events,
            s3_client=s3,
        )
        assert result.failed is True

    def test_access_denied_does_not_false_flag(self):
        # 403 is ambiguous (probe role lacks cross-account read) — must NOT flag degraded.
        events = MagicMock()
        events.describe_rule.return_value = {"State": "ENABLED"}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.side_effect = _client_error("AccessDenied", 403)
        s3.head_bucket.side_effect = _client_error("AccessDenied", 403)
        result = probe.verify_connector_config(
            {"connector_id": "c1", "config": {"bucketName": "b"}},
            events_client=events,
            s3_client=s3,
        )
        assert result.failed is False

    def test_missing_rule_is_disabled(self):
        events = MagicMock()
        events.describe_rule.side_effect = _client_error("ResourceNotFoundException")
        assert probe._rule_enabled(events, "rule") is False

    def test_transient_rule_error_does_not_false_flag(self):
        events = MagicMock()
        events.describe_rule.side_effect = _client_error("ThrottlingException")
        assert probe._rule_enabled(events, "rule") is True


def _series(points):
    return {
        "MetricDataResults": [
            {
                "Id": "q",
                "StatusCode": "Complete",
                "Timestamps": [t for t, _ in points],
                "Values": [v for _, v in points],
            }
        ]
    }


class TestProbeLastIngest:
    def test_returns_latest_ingest_iso(self):
        cw = MagicMock()
        cw.get_metric_data.return_value = _series(
            [
                (datetime(2026, 7, 8, 11, 30, tzinfo=UTC), 4.0),
                (datetime(2026, 7, 8, 11, 0, tzinfo=UTC), 1.0),
            ]
        )
        out = probe.probe_last_ingest(cw, "c1", now=NOW)
        assert out.startswith("2026-07-08T11:30")

    def test_queries_by_search_not_an_exact_dimension_set(self):
        """Regression: the Worker adds TenantId + service dimensions, so a
        {ConnectorId, Origin} query matched no metric and last ingest was never set."""
        cw = MagicMock()
        cw.get_metric_data.return_value = _series([])
        probe.probe_last_ingest(cw, "c1", now=NOW)
        (query,) = cw.get_metric_data.call_args.kwargs["MetricDataQueries"]
        assert query["Expression"].startswith("SUM(SEARCH(")
        assert (
            'ConnectorId="c1"' in query["Expression"] and 'Origin="realtime"' in query["Expression"]
        )
        cw.get_metric_statistics.assert_not_called()

    def test_cloudwatch_error_returns_none(self):
        cw = MagicMock()
        cw.get_metric_data.side_effect = _client_error("InternalError")
        assert probe.probe_last_ingest(cw, "c1", now=NOW) is None


class TestIngestCount:
    """``object_count`` advances one closed window at a time behind a watermark."""

    def test_first_window_starts_at_creation_and_ends_behind_the_lag(self):
        start, end = liveness.ingest_count_window(
            counted_until=None, created_at="2026-07-08T09:02:00+00:00", now=NOW
        )
        assert start == datetime(2026, 7, 8, 9, 0, tzinfo=UTC)  # aligned down
        assert end <= NOW - timedelta(seconds=liveness.INGEST_COUNT_LAG_SECONDS)
        assert int(end.timestamp()) % 300 == 0

    def test_next_window_starts_at_the_watermark(self):
        prev = (NOW - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        start, _ = liveness.ingest_count_window(
            counted_until=prev.isoformat(), created_at="2020-01-01T00:00:00+00:00", now=NOW
        )
        assert start == prev

    def test_no_window_when_already_up_to_date(self):
        _, end = liveness.ingest_count_window(
            counted_until=None, created_at="2026-07-08T00:00:00+00:00", now=NOW
        )
        assert (
            liveness.ingest_count_window(counted_until=end.isoformat(), created_at=None, now=NOW)
            is None
        )

    def test_an_old_connector_is_bounded_by_metric_retention(self):
        start, _ = liveness.ingest_count_window(
            counted_until=None, created_at="2020-01-01T00:00:00+00:00", now=NOW
        )
        assert start >= NOW - timedelta(seconds=liveness.INGEST_COUNT_MAX_LOOKBACK_SECONDS + 300)

    def _connector(self, **extra):
        return {
            "connector_id": "c1",
            "tenant_id": "t1",
            "created_at": "2026-07-08T09:00:00+00:00",
            **extra,
        }

    def test_adds_the_window_count_conditionally_on_the_watermark(self):
        table, cw = MagicMock(), MagicMock()
        cw.get_metric_data.return_value = _series([(NOW, 2.0), (NOW, 3.0)])
        probe._advance_ingest_count(table, "t1", self._connector(), cw_client=cw, now=NOW)
        kwargs = table.update_item.call_args.kwargs
        assert kwargs["ExpressionAttributeValues"][":n"] == 5
        assert kwargs["ConditionExpression"] == "attribute_not_exists(ingest_counted_until)"
        assert "if_not_exists(object_count" in kwargs["UpdateExpression"]
        (query,) = cw.get_metric_data.call_args.kwargs["MetricDataQueries"]
        assert "Origin=" not in query["Expression"], "realtime and sync ingests both count"

    def test_a_concurrent_sweep_that_won_is_not_an_error(self):
        table, cw = MagicMock(), MagicMock()
        cw.get_metric_data.return_value = _series([(NOW, 1.0)])
        table.update_item.side_effect = _client_error("ConditionalCheckFailedException")
        prev = (NOW - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0).isoformat()
        probe._advance_ingest_count(
            table, "t1", self._connector(ingest_counted_until=prev), cw_client=cw, now=NOW
        )
        assert (
            table.update_item.call_args.kwargs["ConditionExpression"]
            == "ingest_counted_until = :prev"
        )

    def test_a_metrics_failure_leaves_the_count_alone(self):
        table, cw = MagicMock(), MagicMock()
        cw.get_metric_data.side_effect = _client_error("InternalError")
        probe._advance_ingest_count(table, "t1", self._connector(), cw_client=cw, now=NOW)
        table.update_item.assert_not_called()


def _signal_updates(table):
    """The signal writes (one per connector), not the ingest-count writes."""
    return [
        c.kwargs
        for c in table.update_item.call_args_list
        if "config_verification_failed" in c.kwargs["UpdateExpression"]
    ]


class TestRunProbe:
    def _tables(self):
        connectors_table = MagicMock()
        connectors_table.scan.return_value = {
            "Items": [
                {"connector_id": "c1", "tenant_id": "t1", "config": {"bucketName": "b1"}},
                {"connector_id": "c2", "tenant_id": "t1", "config": {"bucketName": "b2"}},
            ]
        }
        hr_table = MagicMock()
        hr_table.query.return_value = {"Count": 3}
        return connectors_table, hr_table

    def _healthy_clients(self):
        events = MagicMock()
        events.describe_rule.return_value = {"State": "ENABLED"}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = {"EventBridgeConfiguration": {}}
        cw = MagicMock()
        cw.get_metric_data.return_value = _series([(datetime(2026, 7, 8, 11, 0, tzinfo=UTC), 2.0)])
        return events, s3, cw

    def test_probes_all_connectors_and_persists_signals(self):
        connectors_table, hr_table = self._tables()
        events, s3, cw = self._healthy_clients()

        summary = probe.run_probe(
            connectors_table=connectors_table,
            hr_table=hr_table,
            events_client=events,
            s3_client=s3,
            cw_client=cw,
            now=NOW,
        )
        assert summary["probed"] == 2
        assert summary["degraded"] == 0
        assert summary["backlog_emitted"] == 2
        # Persisted signals per connector (last_successful_ingest stamped from the metric),
        # and each connector's ingest count advanced.
        signals = _signal_updates(connectors_table)
        assert len(signals) == 2
        assert connectors_table.update_item.call_count == 4
        persisted = signals[-1]["ExpressionAttributeValues"]
        assert persisted[":cvf"] is False
        assert ":lsi" in persisted
        # Emitted the backlog gauge.
        cw.put_metric_data.assert_called_once()
        emitted = cw.put_metric_data.call_args.kwargs["MetricData"]
        assert emitted[0]["MetricName"] == "HumanReviewBacklog"

    def test_config_failure_counted_and_persisted(self):
        connectors_table, hr_table = self._tables()
        connectors_table.scan.return_value = {
            "Items": [{"connector_id": "c1", "tenant_id": "t1", "config": {"bucketName": "b1"}}]
        }
        events, s3, cw = self._healthy_clients()
        events.describe_rule.return_value = {"State": "DISABLED"}

        summary = probe.run_probe(
            connectors_table=connectors_table,
            hr_table=hr_table,
            events_client=events,
            s3_client=s3,
            cw_client=cw,
            now=NOW,
        )
        assert summary["degraded"] == 1
        persisted = _signal_updates(connectors_table)[-1]["ExpressionAttributeValues"]
        assert persisted[":cvf"] is True
        assert persisted[":cvr"]  # reasons present

    def test_one_bad_connector_does_not_abort_sweep(self):
        connectors_table, hr_table = self._tables()
        events, s3, cw = self._healthy_clients()
        # The first connector's signal write raises; the second connector must still run
        # (its signal write and its ingest-count write).
        connectors_table.update_item.side_effect = [_client_error("InternalError"), None, None]

        summary = probe.run_probe(
            connectors_table=connectors_table,
            hr_table=hr_table,
            events_client=events,
            s3_client=s3,
            cw_client=cw,
            now=NOW,
        )
        assert summary["probed"] == 2
        assert connectors_table.update_item.call_count == 3

    def test_a_poll_connector_has_no_delivery_config_to_verify(self):
        connectors_table, hr_table = self._tables()
        connectors_table.scan.return_value = {
            "Items": [
                {"connector_id": "c1", "tenant_id": "t1", "config": {"bucketName": "b1"}},
                {
                    "connector_id": "c2",
                    "tenant_id": "t1",
                    "config": {"integrationId": "int-1"},
                    "tick_schedule_name": "ml-dev-connector-c2-tick",
                },
            ]
        }
        events, s3, cw = self._healthy_clients()

        summary = probe.run_probe(
            connectors_table=connectors_table,
            hr_table=hr_table,
            events_client=events,
            s3_client=s3,
            cw_client=cw,
            now=NOW,
        )

        assert summary["degraded"] == 0
        assert summary["backlog_emitted"] == 1
        assert events.describe_rule.call_count == 1
        keys = [c.kwargs["Key"]["PK"] for c in connectors_table.update_item.call_args_list]
        assert all("c2" not in pk for pk in keys)


def test_the_sweep_skips_soft_deleted_connectors():
    """Regression: a deleted connector's INFO row was probed and flagged degraded."""
    from boto3.dynamodb.conditions import Attr

    table = MagicMock()
    table.scan.return_value = {"Items": []}
    probe._scan_connectors(table)
    expression = table.scan.call_args.kwargs["FilterExpression"]
    assert expression == Attr("SK").eq("INFO") & Attr("status").ne("deleted")


class TestRouteReconcile:
    """Stale routes are re-filtered and stamped; failures never stop the sweep (E3)."""

    def _table(self):
        return MagicMock()

    def test_v2_subscribers_are_refiltered_and_the_version_stamped(self):
        from connectors.domain.route_refilter import ROUTE_PATTERN_VERSION

        table, v2 = self._table(), MagicMock()
        connector = {
            "tenant_id": "t",
            "connector_id": "c",
            "config": {"bucketName": "b"},
            "event_bridge_subscriber_arns": "arn:1,arn:2",
        }
        out = probe.reconcile_routes(
            table,
            [connector],
            v2_client=v2,
            events_client_for=lambda r: MagicMock(),
            main_account="1",
            main_region="us-east-1",
        )
        assert out["refiltered"] == 1
        assert [c.kwargs["SubscriberArn"] for c in v2.update_subscriber.call_args_list] == [
            "arn:1",
            "arn:2",
        ]
        values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
        assert values == {":v": ROUTE_PATTERN_VERSION}

    def test_a_classic_rule_is_put_in_its_region(self):
        table, regional = self._table(), MagicMock()
        seen = []
        connector = {
            "tenant_id": "t",
            "connector_id": "c",
            "config": {"bucketName": "b", "bucketRegion": "eu-west-1"},
            "event_bridge_rule_name": "rule-1",
        }
        probe.reconcile_routes(
            table,
            [connector],
            v2_client=MagicMock(),
            events_client_for=lambda r: seen.append(r) or regional,
            main_account="1",
            main_region="us-east-1",
        )
        assert seen == ["eu-west-1"]
        assert regional.put_rule.call_args.kwargs["Name"] == "rule-1"

    def test_a_failure_is_counted_and_not_stamped(self):
        table, v2 = self._table(), MagicMock()
        v2.update_subscriber.side_effect = RuntimeError("throttled")
        connector = {
            "tenant_id": "t",
            "connector_id": "c",
            "config": {"bucketName": "b"},
            "event_bridge_subscriber_arns": "arn:1",
        }
        out = probe.reconcile_routes(
            table,
            [connector],
            v2_client=v2,
            events_client_for=lambda r: MagicMock(),
            main_account="1",
            main_region="us-east-1",
        )
        assert out == {
            "refiltered": 0,
            "refilter_failed": 1,
            "refilter_denied": 0,
            "marked_stale": 0,
        }
        table.update_item.assert_not_called()

    @staticmethod
    def _remote_connector(**over):
        return {
            "tenant_id": "t",
            "connector_id": "c",
            "config": {"bucketName": "b"},
            "event_bridge_rule_name": "r",
            "deployment_account_id": "999",
            "deployment_region": "ap-south-1",
            **over,
        }

    def _reconcile(self, table, connectors, **kw):
        return probe.reconcile_routes(
            table,
            connectors,
            v2_client=MagicMock(),
            events_client_for=lambda r: MagicMock(),
            main_account="1",
            main_region="us-east-1",
            **kw,
        )

    def test_a_remote_route_is_refiltered_through_the_assumed_role(self):
        from connectors.domain.route_refilter import ROUTE_PATTERN_VERSION

        table, remote, seen = self._table(), MagicMock(), []
        out = self._reconcile(
            table,
            [self._remote_connector(route_pattern_stale=True)],
            remote_events_client_for=lambda item: seen.append(item) or remote,
        )
        assert out["refiltered"] == 1 and out["refilter_denied"] == 0
        assert seen[0]["credentials"] == {
            "source": "satellite_directory",
            "tenant_id": "t",
            "account_id": "999",
        }
        assert seen[0]["region"] == "ap-south-1"
        assert remote.put_rule.call_args.kwargs["Name"] == "r"
        assert remote.put_rule.call_args.kwargs["State"] == "ENABLED"
        update = table.update_item.call_args.kwargs
        assert update["ExpressionAttributeValues"] == {":v": ROUTE_PATTERN_VERSION}
        assert "REMOVE #s" in update["UpdateExpression"]

    def test_a_denied_assume_keeps_the_connector_stale_and_the_sweep_going(self):
        table = self._table()
        good_events = MagicMock()

        def remote_for(item):
            if item["connector"]["connector_id"] == "bad":
                raise probe.RouteRefilterDenied("AssumeRole refused")
            return good_events

        out = self._reconcile(
            table,
            [
                self._remote_connector(connector_id="bad"),
                self._remote_connector(connector_id="good"),
            ],
            remote_events_client_for=remote_for,
        )
        assert out["refiltered"] == 1 and out["refilter_denied"] == 1
        assert out["marked_stale"] == 1
        stamped = [c.kwargs["ExpressionAttributeValues"] for c in table.update_item.call_args_list]
        assert {":t": True} in stamped
        assert good_events.put_rule.call_count == 1

    def test_a_denied_put_rule_keeps_the_connector_stale(self):
        from botocore.exceptions import ClientError

        table, remote = self._table(), MagicMock()
        remote.put_rule.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "PutRule"
        )
        out = self._reconcile(
            table, [self._remote_connector()], remote_events_client_for=lambda item: remote
        )
        assert out["refiltered"] == 0 and out["refilter_denied"] == 1
        assert table.update_item.call_args.kwargs["ExpressionAttributeValues"] == {":t": True}

    def test_a_remote_route_with_no_credentials_source_is_marked_stale(self):
        table = self._table()
        out = self._reconcile(table, [self._remote_connector()])
        assert out["marked_stale"] == 1 and out["refilter_denied"] == 1
        assert table.update_item.call_args.kwargs["ExpressionAttributeValues"] == {":t": True}

    def test_an_unreachable_external_route_is_only_marked_stale(self):
        table = self._table()
        out = self._reconcile(table, [self._remote_connector(event_bridge_rule_name="")])
        assert out["marked_stale"] == 1 and out["refilter_denied"] == 0
        assert table.update_item.call_args.kwargs["ExpressionAttributeValues"] == {":t": True}


class TestRemoteEventsClient:
    """``_remote_events_client_for`` assumes the satellite's provisioning role."""

    ITEM = {
        "region": "ap-south-1",
        "credentials": {"source": "satellite_directory", "tenant_id": "t", "account_id": "999"},
    }

    def test_it_assumes_the_provisioning_role_as_ml_route_refilter(self):
        sat = {"provisioningRoleArn": "arn:aws:iam::999:role/MediaLakeTrustRole", "externalId": "x"}
        sts = MagicMock()
        sts.assume_role.return_value = {
            "Credentials": {"AccessKeyId": "a", "SecretAccessKey": "s", "SessionToken": "t"}
        }
        with (
            patch.object(
                probe.satellite_directory, "satellite_for_account", return_value=sat
            ) as lookup,
            patch.object(probe.boto3, "client") as client,
        ):
            client.side_effect = lambda name, **kw: sts if name == "sts" else MagicMock(kw=kw)
            events = probe._remote_events_client_for(self.ITEM)
        lookup.assert_called_once_with("t", "999", active_only=False)
        kwargs = sts.assume_role.call_args.kwargs
        assert kwargs["RoleArn"] == sat["provisioningRoleArn"]
        assert kwargs["ExternalId"] == "x"
        assert kwargs["RoleSessionName"] == "ml-route-refilter"
        assert events.kw["region_name"] == "ap-south-1"

    def test_an_unknown_satellite_is_denied(self):
        with patch.object(probe.satellite_directory, "satellite_for_account", return_value=None):
            with pytest.raises(probe.RouteRefilterDenied):
                probe._remote_events_client_for(self.ITEM)

    def test_a_refused_assume_is_denied(self):
        from botocore.exceptions import ClientError

        sat = {"provisioningRoleArn": "arn:r", "externalId": "x"}
        sts = MagicMock()
        sts.assume_role.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "no"}}, "AssumeRole"
        )
        with (
            patch.object(probe.satellite_directory, "satellite_for_account", return_value=sat),
            patch.object(probe.boto3, "client", return_value=sts),
        ):
            with pytest.raises(probe.RouteRefilterDenied):
                probe._remote_events_client_for(self.ITEM)


class _LifecycleS3:
    def get_bucket_versioning(self, **_kw):
        return {"Status": "Enabled"}

    def get_bucket_lifecycle_configuration(self, **_kw):
        return {
            "Rules": [
                {
                    "ID": "keep-3",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "NoncurrentVersionExpiration": {"NewerNoncurrentVersions": 2},
                }
            ]
        }


def test_a_scheduled_retention_change_is_stored_pushed_and_audited():
    """Lifecycle edits emit no S3 event; the daily re-read records the change."""
    now = datetime(2026, 11, 17, tzinfo=UTC)
    connector = {
        "connector_id": "conn-1",
        "tenant_id": "t1",
        "lambda_function_name": "ml-dev-connector-conn-1-ingest",
        "version_retention": {"mode": "match_s3"},
        "effective_version_retention": {
            "mode": "match_s3",
            "max_versions": 10,
            "source": "s3_days_fallback",
            "evaluated_at": (now - timedelta(days=2)).isoformat(),
        },
    }
    table, pushed, audited = MagicMock(), [], []
    summary = probe.refresh_retention(
        table,
        [connector],
        s3_client_for=lambda _c: _LifecycleS3(),
        now=now,
        push_worker_env=lambda fn, policy: pushed.append((fn, policy)),
        publish_retention_change=lambda c, detail: audited.append(detail),
    )
    assert summary == {"retention_refreshed": 1, "retention_changed": 1}
    assert pushed[0][0] == "ml-dev-connector-conn-1-ingest"
    (detail,) = audited
    assert detail["trigger"] == "scheduled"
    assert (detail["previous"]["max_versions"], detail["current"]["max_versions"]) == (10, 3)


def test_an_unchanged_scheduled_retention_is_not_audited():
    now = datetime(2026, 11, 17, tzinfo=UTC)
    connector = {
        "connector_id": "conn-1",
        "tenant_id": "t1",
        "version_retention": {"mode": "match_s3"},
        "effective_version_retention": {
            "mode": "match_s3",
            "max_versions": 3,
            "source": "s3_lifecycle",
            "s3": {"versioning": "Enabled", "rule_id": "keep-3", "newer_noncurrent_versions": 2},
            "inherited": False,
            "evaluated_at": (now - timedelta(days=2)).isoformat(),
        },
    }
    audited: list = []
    probe.refresh_retention(
        MagicMock(),
        [connector],
        s3_client_for=lambda _c: _LifecycleS3(),
        now=now,
        publish_retention_change=lambda c, detail: audited.append(detail),
    )
    assert audited == []
