"""Sweeper pass 5 — voiceprint retention.

Only a tenant that set ``identity.voiceprintRetentionDays`` is walked, and one tenant's
failure never stops the others.

"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

_entities_src = str(Path(__file__).resolve().parents[3] / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_TABLE_NAME", "test-entities-table")

from workers.erasure import sweeper  # noqa: E402


def test_only_tenants_with_a_retention_are_swept_and_a_failure_is_contained(monkeypatch):
    identity = MagicMock()
    identity.list_active_tenants.return_value = ["t-none", "t-30", "t-broken"]
    identity.get_voice_settings.side_effect = lambda tenant: {
        "t-none": {"voiceprints": "persistent"},
        "t-30": {"voiceprints": "persistent", "voiceprint_retention_days": 30},
        "t-broken": {"voiceprints": "persistent", "voiceprint_retention_days": 7},
    }[tenant]
    swept: list[tuple[str, int]] = []

    def _sweep(_identity, tenant_id, *, retention_days, now):
        if tenant_id == "t-broken":
            raise RuntimeError("throttled")
        swept.append((tenant_id, retention_days))
        return 3

    monkeypatch.setattr(sweeper, "_voice_identity", lambda: identity)
    monkeypatch.setattr(sweeper.voice_lifecycle, "sweep_retention", _sweep)

    result = sweeper.sweep_voice_retention(now=datetime(2026, 11, 30, tzinfo=UTC))

    assert swept == [("t-30", 30)]
    assert result == {"tenants": 3, "tenantsSwept": 2, "detached": 3, "failed": 1}


def test_pass_6_sweeps_persistent_tenants_with_their_retention(monkeypatch):
    identity = MagicMock()
    identity.list_active_tenants.return_value = ["t-off", "t-on", "t-broken"]
    identity.get_voice_settings.side_effect = lambda tenant: {
        "t-off": {"voiceprints": "hour_only"},
        "t-on": {
            "voiceprints": "persistent",
            "voice_cluster_unbound_retention_days": 14,
            "voiceprint_retention_days": 90,
        },
        "t-broken": {"voiceprints": "persistent"},
    }[tenant]
    calls: list[tuple] = []

    def _sweep(tenant_id, *, unbound_days, bound_days, now):
        if tenant_id == "t-broken":
            raise RuntimeError("throttled")
        calls.append((tenant_id, unbound_days, bound_days))
        return {"unbound_deleted": 2, "bound_deleted": 1, "repaired": 0}

    monkeypatch.setattr(sweeper, "_voice_identity", lambda: identity)
    monkeypatch.setattr(sweeper.voice_lifecycle, "sweep_registry", _sweep)

    result = sweeper.sweep_voice_registry(now=datetime(2026, 11, 30, tzinfo=UTC))

    assert calls == [("t-on", 14, 90)]
    assert result["tenantsSwept"] == 2 and result["failed"] == 1
    assert result["unbound_deleted"] == 2 and result["bound_deleted"] == 1
