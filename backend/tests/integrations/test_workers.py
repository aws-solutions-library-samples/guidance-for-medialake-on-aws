"""Tests for Integration Service worker Lambdas.

Tests the Token Refresh Worker and Rotation Reminder Worker handlers.
"""

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

# The workers import ``domain`` flat, as the Lambda layer lays it out.
_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
for _name in list(sys.modules):
    if _name.split(".")[0] in ("domain", "infra"):
        _file = getattr(sys.modules[_name], "__file__", "") or ""
        if not _file.startswith(str(_INTEGRATIONS_SRC)):
            del sys.modules[_name]
if str(_INTEGRATIONS_SRC) in sys.path:
    sys.path.remove(str(_INTEGRATIONS_SRC))
sys.path.insert(0, str(_INTEGRATIONS_SRC))

# The worker handlers read their table name and build their boto3 clients at
# MODULE level (Lambda cold-start style), so the environment must be in place
# before any test imports them.
os.environ.setdefault("INTEGRATIONS_TABLE_NAME", "test-integrations")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# ---------------------------------------------------------------------------
# Token Refresh Worker Tests
# ---------------------------------------------------------------------------


class TestTokenRefreshWorker:
    """Tests for the token refresh worker handler."""

    def _make_sqs_event(self, records: list[dict]) -> dict:
        """Build a minimal SQS event."""
        return {
            "Records": [
                {
                    "messageId": f"msg-{i}",
                    "body": json.dumps(rec),
                }
                for i, rec in enumerate(records)
            ]
        }

    @patch("integrations.workers.token_refresh.handler._table")
    @patch("integrations.workers.token_refresh.handler._secrets_client")
    @patch("integrations.workers.token_refresh.handler.publish_detail")
    def test_skips_non_active_integration(self, mock_events, mock_secrets, mock_table):
        """Non-active integrations are skipped."""
        from integrations.workers.token_refresh.handler import _process_refresh

        mock_table.get_item.return_value = {
            "Item": {
                "status": "deleted",
                "tenant_id": "t1",
                "integration_id": "i1",
            }
        }

        result = _process_refresh("t1", "i1")
        assert result["status"] == "skipped"
        assert result["reason"] == "not_active"

    @patch("integrations.workers.token_refresh.handler._table")
    @patch("integrations.workers.token_refresh.handler._secrets_client")
    @patch("integrations.workers.token_refresh.handler.publish_detail")
    def test_skips_when_not_due(self, mock_events, mock_secrets, mock_table):
        """Tokens not within the 5-minute buffer are skipped."""
        from integrations.workers.token_refresh.handler import _process_refresh

        future_expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        mock_table.get_item.return_value = {
            "Item": {
                "status": "active",
                "tenant_id": "t1",
                "integration_id": "i1",
                "oauth_state": {"tokenExpiresAt": future_expiry},
            }
        }

        result = _process_refresh("t1", "i1")
        assert result["status"] == "skipped"
        assert result["reason"] == "not_due"

    @patch("integrations.workers.token_refresh.handler._table")
    def test_skips_not_found(self, mock_table):
        """Missing integrations are skipped."""
        from integrations.workers.token_refresh.handler import _process_refresh

        mock_table.get_item.return_value = {}

        result = _process_refresh("t1", "i1")
        assert result["status"] == "skipped"
        assert result["reason"] == "not_found"

    def test_needs_refresh_within_buffer(self):
        """Token expiring within 5 minutes should need refresh."""
        from integrations.workers.token_refresh.handler import _needs_refresh

        expiry = (datetime.now(UTC) + timedelta(minutes=3)).isoformat()
        assert _needs_refresh({"tokenExpiresAt": expiry}) is True

    def test_needs_refresh_not_within_buffer(self):
        """Token expiring in 1 hour should not need refresh."""
        from integrations.workers.token_refresh.handler import _needs_refresh

        expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        assert _needs_refresh({"tokenExpiresAt": expiry}) is False

    def test_needs_refresh_no_expiry(self):
        """Missing tokenExpiresAt returns False."""
        from integrations.workers.token_refresh.handler import _needs_refresh

        assert _needs_refresh({}) is False

    def test_needs_refresh_already_expired(self):
        """Already expired token should need refresh."""
        from integrations.workers.token_refresh.handler import _needs_refresh

        expiry = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
        assert _needs_refresh({"tokenExpiresAt": expiry}) is True

    @patch("integrations.workers.token_refresh.handler._release_refresh_lock")
    @patch("integrations.workers.token_refresh.handler._acquire_refresh_lock")
    @patch("integrations.workers.token_refresh.handler._table")
    def test_skips_when_lock_held(self, mock_table, mock_acquire, mock_release):
        """Skips refresh when another instance holds the lock."""
        from integrations.workers.token_refresh.handler import _process_refresh

        near_expiry = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
        mock_table.get_item.return_value = {
            "Item": {
                "status": "active",
                "tenant_id": "t1",
                "integration_id": "i1",
                "oauth_state": {"tokenExpiresAt": near_expiry},
            }
        }
        mock_acquire.return_value = False

        result = _process_refresh("t1", "i1")
        assert result["status"] == "skipped"
        assert result["reason"] == "lock_held"


# ---------------------------------------------------------------------------
# Rotation Reminder Worker Tests
# ---------------------------------------------------------------------------


class TestRotationReminderWorker:
    """Tests for the rotation reminder worker handler."""

    def test_evaluate_reminders_due(self):
        """Reminder is due when days_until <= threshold."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        next_rotation = (now + timedelta(days=5)).isoformat()

        integration = {
            "integration_id": "i1",
            "rotation_config": {
                "enabled": True,
                "next_rotation_at": next_rotation,
                "reminder_days_before": [14, 7, 3, 1],
            },
        }

        result = _evaluate_reminders(integration, now)
        # 5 days until rotation, so 7 and 14 match; we return the smallest
        assert result == [7]

    def test_evaluate_reminders_not_due(self):
        """No reminder when rotation is far away."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        next_rotation = (now + timedelta(days=30)).isoformat()

        integration = {
            "integration_id": "i1",
            "rotation_config": {
                "enabled": True,
                "next_rotation_at": next_rotation,
                "reminder_days_before": [14, 7, 3, 1],
            },
        }

        result = _evaluate_reminders(integration, now)
        assert result == []

    def test_evaluate_reminders_past_due(self):
        """Past-due rotation returns [0]."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        next_rotation = (now - timedelta(days=2)).isoformat()

        integration = {
            "integration_id": "i1",
            "rotation_config": {
                "enabled": True,
                "next_rotation_at": next_rotation,
                "reminder_days_before": [14, 7, 3, 1],
            },
        }

        result = _evaluate_reminders(integration, now)
        assert result == [0]

    def test_evaluate_reminders_no_config(self):
        """No rotation config returns empty."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        result = _evaluate_reminders({"rotation_config": None}, now)
        assert result == []

    def test_evaluate_reminders_no_next_rotation(self):
        """Missing next_rotation_at returns empty."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        integration = {
            "rotation_config": {
                "enabled": True,
                "next_rotation_at": None,
                "reminder_days_before": [7],
            },
        }
        result = _evaluate_reminders(integration, now)
        assert result == []

    def test_evaluate_reminders_exact_threshold(self):
        """Reminder fires when days_until exactly equals a threshold."""
        from integrations.workers.rotation_reminder.handler import _evaluate_reminders

        now = datetime.now(UTC)
        next_rotation = (now + timedelta(days=7)).isoformat()

        integration = {
            "integration_id": "i1",
            "rotation_config": {
                "enabled": True,
                "next_rotation_at": next_rotation,
                "reminder_days_before": [14, 7, 3, 1],
            },
        }

        result = _evaluate_reminders(integration, now)
        assert result == [7]

    @patch("integrations.workers.rotation_reminder.handler._publish_event")
    @patch("integrations.workers.rotation_reminder.handler._scan_rotation_enabled_integrations")
    def test_process_reminders_publishes_events(self, mock_scan, mock_publish):
        """Reminders are published for due integrations."""
        from integrations.workers.rotation_reminder.handler import _process_reminders

        now = datetime.now(UTC)
        next_rotation = (now + timedelta(days=5)).isoformat()

        mock_scan.return_value = [
            {
                "tenant_id": "t1",
                "integration_id": "i1",
                "name": "my-integration",
                "rotation_config": {
                    "enabled": True,
                    "next_rotation_at": next_rotation,
                    "reminder_days_before": [14, 7, 3, 1],
                },
            }
        ]

        result = _process_reminders(now)
        assert result["reminders_sent"] == 1
        assert result["total_scanned"] == 1

        mock_publish.assert_called_once()
        call_args = mock_publish.call_args
        assert (
            call_args[1]["detail_type"] == "RotationReminderDue"
            or call_args[0][1] == "RotationReminderDue"
        )

    @patch("integrations.workers.rotation_reminder.handler._publish_event")
    @patch("integrations.workers.rotation_reminder.handler._scan_rotation_enabled_integrations")
    def test_process_reminders_skips_not_due(self, mock_scan, mock_publish):
        """Integrations not due for reminder are skipped."""
        from integrations.workers.rotation_reminder.handler import _process_reminders

        now = datetime.now(UTC)
        next_rotation = (now + timedelta(days=60)).isoformat()

        mock_scan.return_value = [
            {
                "tenant_id": "t1",
                "integration_id": "i1",
                "name": "my-integration",
                "rotation_config": {
                    "enabled": True,
                    "next_rotation_at": next_rotation,
                    "reminder_days_before": [14, 7, 3, 1],
                },
            }
        ]

        result = _process_reminders(now)
        assert result["reminders_sent"] == 0
        assert result["skipped"] == 1
        mock_publish.assert_not_called()

    @patch("integrations.workers.rotation_reminder.handler._publish_event")
    @patch("integrations.workers.rotation_reminder.handler._scan_rotation_enabled_integrations")
    def test_process_reminders_empty_scan(self, mock_scan, mock_publish):
        """No integrations found results in zero reminders."""
        from integrations.workers.rotation_reminder.handler import _process_reminders

        now = datetime.now(UTC)
        mock_scan.return_value = []

        result = _process_reminders(now)
        assert result["reminders_sent"] == 0
        assert result["skipped"] == 0
        assert result["total_scanned"] == 0
        mock_publish.assert_not_called()
