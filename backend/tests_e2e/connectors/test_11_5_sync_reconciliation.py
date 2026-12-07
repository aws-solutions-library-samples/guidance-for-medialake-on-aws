"""Sync reconciliation & concurrency isolation."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


class TestSyncReconciliation:
    def test_manual_sync_reconciles_and_guards_double_trigger(self, helpers):
        api, cid = helpers.api, helpers.connector_id

        trigger = api.post(f"connectors/{cid}/sync", expected=(200, 202))["data"]
        job_id = trigger["syncId"]
        assert trigger["status"] == "syncing"

        # 409 while active.
        api.post(f"connectors/{cid}/sync", expected=(409,))

        # Batch job card goes live: real batch jobId + progress + badge.
        # (The JOB# row appears a few seconds after trigger — the card 404s until then.)
        def _card_live():
            c = api.data(f"connectors/{cid}/sync/{job_id}/batch")
            return c if c and c.get("batchJobId") else None

        card = helpers.wait_for(_card_live, timeout=300, interval=10, desc="batch job submitted")
        assert card["workerBadge"].startswith("Same Worker v")
        assert card["progress"]["discovered"] >= 1

        # The run completes and the lock releases (completion monitor, ≤ ~2 min sweep).
        def _final():
            s = api.data(f"connectors/{cid}/sync/{job_id}")
            return s if s and s.get("status") in ("completed", "failed") else None

        final = helpers.wait_for(_final, timeout=600, interval=15, desc="sync completion")
        assert final["status"] == "completed", f"sync failed: {final}"
        stats = final["stats"]
        # Idempotent reconcile: already-registered objects resolve no_op/skip —
        # a re-sync over a registered scope must not error.
        assert stats["errors"] == 0

        # History records the run. The envelope wraps lists as {items: [...]}.
        history = api.data(f"connectors/{cid}/sync") or []
        if isinstance(history, dict):
            history = history.get("items", [])
        assert any(h.get("syncId") == job_id for h in history), f"run missing: {history}"

        # Lock released: a new trigger is accepted, then cancelled to restore state.
        again = api.post(f"connectors/{cid}/sync", expected=(200, 202))["data"]
        api.post(f"connectors/{cid}/sync/{again['syncId']}/cancel", expected=(200,))
