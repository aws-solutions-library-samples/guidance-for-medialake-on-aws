"""SfnTargetRepository.list_all — the cross-tenant invoker-policy derivation read.

The ``ext-sfn-invoker`` role is per-deployment, so the policy derived from the
registry must be derived from the WHOLE registry. These tests pin the two ways
that read can silently go wrong: dropping rows behind a pagination boundary, and
letting non-target rows from the shared integrations table leak in.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from integrations.infra.sfn_target_repository import SfnTargetRepository


def _row(tenant: str, target: str, **extra) -> dict:
    return {
        "PK": f"TENANT#{tenant}#SFN_TARGET#{target}",
        "SK": "METADATA",
        "GSI1PK": f"TENANT#{tenant}#SFN_TARGETS",
        "GSI1SK": f"NAME#{target}",
        "tenant_id": tenant,
        "target_id": target,
        **extra,
    }


class TestListAll:
    def test_returns_every_tenants_rows(self):
        table = MagicMock()
        table.scan.return_value = {
            "Items": [_row("tenant-a", "machine-a"), _row("tenant-b", "machine-b")]
        }
        repo = SfnTargetRepository(table=table)

        rows = repo.list_all()

        assert {r["tenant_id"] for r in rows} == {"tenant-a", "tenant-b"}
        # Key attributes are stripped, matching list_by_tenant's shape.
        assert all("PK" not in r and "GSI1PK" not in r for r in rows)

    def test_follows_pagination_to_the_end(self):
        """A LastEvaluatedKey must never truncate the derivation.

        A dropped page here is a dropped IAM statement: the next sync would
        REPLACE the policy without that page's targets, revoking permissions
        no administrator asked to revoke.
        """
        table = MagicMock()
        table.scan.side_effect = [
            {"Items": [_row("tenant-a", "machine-a")], "LastEvaluatedKey": {"PK": "x"}},
            {"Items": [_row("tenant-b", "machine-b")]},
        ]
        repo = SfnTargetRepository(table=table)

        rows = repo.list_all()

        assert len(rows) == 2
        assert table.scan.call_count == 2
        # The second call resumes where the first stopped.
        assert table.scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "x"}

    def test_scan_is_filtered_to_sfn_target_metadata_rows(self):
        """The integrations table is shared; only registry rows may feed the policy."""
        table = MagicMock()
        table.scan.return_value = {"Items": []}
        repo = SfnTargetRepository(table=table)

        repo.list_all()

        kwargs = table.scan.call_args.kwargs
        assert "#SFN_TARGET#" in str(kwargs["ExpressionAttributeValues"][":marker"])
        assert kwargs["ExpressionAttributeValues"][":meta"] == "METADATA"
        assert "contains(PK" in kwargs["FilterExpression"]
