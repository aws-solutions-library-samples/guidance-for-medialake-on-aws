"""What a kept erasure row may still say."""

import sys
from decimal import Decimal
from pathlib import Path

_src = str(Path(__file__).resolve().parents[2] / "src" / "audit")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.erasure_records import is_kept, scrub_detail  # noqa: E402


def test_only_the_erasure_events_are_kept():
    assert is_kept("TenantDataErased") and is_kept("TenantDeletionRequested")
    assert is_kept("TenantErasureVerified")
    assert not is_kept("UserCreated")


def test_unknown_fields_are_dropped_and_people_are_blanked():
    out = scrub_detail(
        {
            "tenant_id": "t",
            "email": "a@b.c",
            "name": "Ann",
            "requested_by": "Ann <a@b.c>",
            "performed_by": "system:x",
            "counts": {"a": Decimal(2), "b": "text", "c": True},
        }
    )
    assert out == {
        "tenant_id": "t",
        "requested_by": "",
        "performed_by": "system:x",
        "counts": {"a": Decimal(2)},
    }


def test_a_detail_that_is_not_a_mapping_becomes_empty():
    assert scrub_detail("x") == {}


def test_a_domains_numeric_counters_are_kept():
    out = scrub_detail(
        {"items_deleted": 4, "teams_deleted": Decimal(2), "verified": True, "x": "a"}
    )
    assert out == {"items_deleted": 4, "teams_deleted": Decimal(2), "verified": True}


def test_after_erasure_started_only_erasure_events_are_admitted():
    from domain.erasure_records import admit_after_erasure

    assert admit_after_erasure("UserDeleted", {"tenant_id": "t"}) is None
    assert admit_after_erasure(
        "TenantDeletionRequested", {"requested_by": "a@b.c", "tenant_id": "t"}
    ) == {
        "requested_by": "",
        "tenant_id": "t",
    }


def test_the_tenant_deletion_itself_is_kept():
    """Who deleted the tenant must outlive the tenant: found live, the wipe erased the
    critical ``TenantDeleted`` row and left only an unlabelled deletion request."""
    assert is_kept("TenantDeleted")


def test_a_kept_row_keeps_its_activity_without_names():
    """The Activity log lists a kept row by its block, so the block survives the scrub:
    action, resource and severity as they were; the actor by id only (a pseudonymous
    platform-operator id, no name or email); no labels."""
    out = scrub_detail(
        {
            "tenant_id": "t",
            "deleted_by": "u-9",
            "activity": {
                "actor": {"id": "user:u-9", "type": "user", "label": "Ann Smith"},
                "action": "deleted",
                "resource": {"type": "tenant", "id": "t", "label": "Example News"},
                "severity": "critical",
            },
        }
    )
    assert out["activity"] == {
        "actor": {"id": "user:u-9", "type": "user", "label": ""},
        "action": "deleted",
        "resource": {"type": "tenant", "id": "t", "label": ""},
        "severity": "critical",
    }
    assert "deleted_by" not in out


def test_a_malformed_activity_block_is_dropped():
    assert "activity" not in scrub_detail({"tenant_id": "t", "activity": "x"})
