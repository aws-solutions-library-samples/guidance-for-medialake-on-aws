"""Asset SubjectAdapter — wires the shared comment core to assets.

Provides the entire asset-specific surface the subject-agnostic comment engine
needs: where comments are stored (the OWNING asset's own partition in the assets
table — for the asset and for every asset segment of it), whether the caller may
read the subject, and how to deep-link a comment for notifications. The engine
(``shared_utilities.comments``) depends only on this adapter, so entity comments
later supply their own equivalent with no engine change.
"""

from __future__ import annotations

import os

from infra import keys
from infra.repositories import AssetRepository

from shared_utilities.refs import Ref, owning_asset_id, serialize_extent_param

_ASSETS_TABLE = os.environ.get("ASSETS_TABLE_NAME", "")


class AssetSubjectAdapter:
    """SubjectAdapter for ``asset`` and ``asset_segment`` refs."""

    subject_kinds = ("asset", "asset_segment")

    def __init__(self, repository: AssetRepository | None = None) -> None:
        self._repo = repository or AssetRepository(_ASSETS_TABLE)

    def owner_id(self, subject: Ref) -> str:
        """A segment's comments live with its owning asset."""
        owner = owning_asset_id(subject)
        if not owner:
            raise ValueError("an asset comment subject must name an owning asset")
        return owner

    def partition_key(self, tenant_id: str, owner_id: str) -> str:
        """Comments co-locate in the owning asset's partition (assets single-table)."""
        return keys.asset_pk(tenant_id, owner_id)

    def table_name(self) -> str:
        return _ASSETS_TABLE

    def can_read(self, ctx, subject: Ref) -> bool:
        """True if the caller may read the OWNING asset.

        The authorizer already gated the route on ``assets.comments:*``; this is
        the concrete tenant/existence chokepoint — the asset must exist in the
        caller's tenant. A segment is read-gated on its asset: an extent adds no
        access of its own. Mirrors ``assets/domain/resolve_authz.py``: a stable
        seam that v1 satisfies via tenant-scoped existence, with per-asset Cedar
        able to tighten the body later without changing callers.
        """
        return self._repo.find_meta_core(ctx.tenant_id, self.owner_id(subject)) is not None

    def deep_link(self, subject: Ref, comment_id: str) -> str:
        """Asset-detail Comments deep link; a segment also carries ``seg=``."""
        owner = self.owner_id(subject)
        if subject.kind == "asset_segment":
            return (
                f"/assets/{owner}?seg={serialize_extent_param(subject.extent)}&comment={comment_id}"
            )
        return f"/assets/{owner}?comment={comment_id}"
