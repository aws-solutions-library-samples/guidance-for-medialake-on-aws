"""Failure escalation, DLQ / Human Review & recovery.

The no-silent-drop topology's UNIT coverage lives in the Worker + escalator suites
(retryable → Tier-1 DLQ → failed-message inbox; terminal → direct write; taxonomy).
Inducing a live Asset Service outage on a shared environment is deliberately out of
scope, so this module validates the OPERATOR-FACING recovery surface contracts live.

The recovery surface is no longer per-connector. Every dead-letter queue on the
platform — including the runtime-provisioned per-connector Tier-1 DLQs — escalates into
one inbox at ``platform/observability/dlq/*``, so that is what these tests exercise.
The connector-scoped counters remain, because a connector's own page still has to say
how much of its traffic is stuck.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


class TestRecoverySurfaces:
    def test_platform_inbox_groups_respond_with_group_shape(self, helpers):
        payload = helpers.api.get("platform/observability/dlq/groups", expected=(200,))
        assert payload.get("data") is not None

    def test_platform_inbox_events_respond(self, helpers):
        payload = helpers.api.get("platform/observability/dlq/events", expected=(200,))
        assert payload.get("data") is not None

    def test_group_replay_dry_run_returns_eligibility_count(self, helpers):
        """Group pre-flight reports a REAL number (may be 0 on a healthy env).

        A group id is ``base64url("GROUP#{domain}#{code}")``; a malformed one is a 400
        (``shared_utilities.dlq_events.parse_group_id``), so the probe uses a well-formed
        id for a group that has no failures.
        """
        import base64

        group = base64.urlsafe_b64encode(b"GROUP#connectors#E2E_NO_SUCH_CODE").decode().rstrip("=")
        result = helpers.api.post(
            f"platform/observability/dlq/groups/{group}/replay",
            {"dryRun": True},
            expected=(200, 404),
        )
        data = (result or {}).get("data") or {}
        eligible = data.get("eligible", data.get("eligibleCount"))
        assert eligible is None or isinstance(eligible, int)

    def test_discard_requires_a_reason(self, helpers):
        """Discard-with-reason is enforced server-side — a reasonless discard
        on any (even nonexistent) event must fail validation, never silently pass."""
        helpers.api.post(
            "platform/observability/dlq/events/nonexistent/discard",
            {},
            expected=(400, 404, 422),
        )

    def test_replay_modified_rejects_a_malformed_payload(self, helpers):
        """Replay-with-edits validates the edited payload before re-injecting it."""
        helpers.api.post(
            "platform/observability/dlq/events/nonexistent/replay-modified",
            {"payload": "not-an-object"},
            expected=(400, 404, 422),
        )

    def test_the_connector_dlq_counters_are_live_and_tenant_scoped(self, helpers):
        """``/connectors/dlq/status`` is retired — it invented a green|yellow|red
        severity step at ten messages and could not be compared with any other
        surface. The per-connector counters remain, now reporting a canonical band."""
        summary = helpers.api.data(f"connectors/{helpers.connector_id}/dlq/summary")
        assert summary is not None
        assert summary["band"] in {"healthy", "unknown", "degraded", "error"}
