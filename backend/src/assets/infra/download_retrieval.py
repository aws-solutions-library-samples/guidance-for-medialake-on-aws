"""``RetrievalPort`` over the connector Worker: a download's retrieval is a ``restore_archived``.

The asset service holds no ``s3:RestoreObject`` grant, because only the connector that
owns a bucket writes to it. A download that
needs offline bytes asks the file's connector, through ``POST /connectors/{id}/tier-object``,
exactly as a user's retrieval does (``api/routes/storage_tiering.retrieve_representation``);
the Worker restores the object on its own role, in the bucket's own account.
"""

from __future__ import annotations

import os

from domain.download_jobs import DownloadFile
from domain.download_ports import RetrievalRefused
from domain.storage_roots import MANAGED_ROOT_IDS
from infra import tier_commands
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository


class ConnectorRetrieval:
    """Resolve the file's connector from its Location, then send the command."""

    def __init__(self, assets_repo, roots: RootDirectory | None = None) -> None:
        self._repo = assets_repo
        self._roots = roots or RootDirectory(
            StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
        )

    def request(
        self,
        tenant_id: str,
        file: DownloadFile,
        *,
        days: int | None,
        retrieval_tier: str,
        request_id: str,
    ) -> None:
        root_id = self._root_id(tenant_id, file)
        if root_id in MANAGED_ROOT_IDS:
            raise RetrievalRefused(
                "RETRIEVAL_NOT_SUPPORTED",
                "a platform-managed bucket never holds offline bytes to retrieve",
            )
        root = self._roots.get(tenant_id, root_id) if root_id else None
        if root is None:
            raise RetrievalRefused("ROOT_NOT_FOUND", f"no storage root {root_id!r} for the file")
        # The connectors API restores the key in the CONNECTOR's bucket; a Location in any
        # other bucket would have a different object retrieved in its place.
        if root.locator.bucket != file.bucket:
            raise RetrievalRefused(
                "RETRIEVAL_NOT_SUPPORTED",
                f"the file is in {file.bucket!r}, not its connector's bucket",
            )
        status, answer = tier_commands.request_tier_object(
            tenant_id,
            connector_id=root_id,
            body={
                "command": "restore_archived",
                "key": file.key,
                "objectVersionId": file.object_version_id,
                "retrievalTier": retrieval_tier,
                "days": days,
                "assetId": file.asset_id,
                "representationId": file.representation_id,
                "requestId": request_id,
            },
        )
        if status < 400:
            return
        if status >= 500 or status == 429:
            # Transient: raising retries the step, and the file is asked again.
            raise RuntimeError(f"the connectors API answered {status} to a retrieval")
        detail = (answer.get("error") or {}) if isinstance(answer, dict) else {}
        raise RetrievalRefused(
            str(detail.get("code") or ("CONNECTOR_NOT_FOUND" if status == 404 else "TIER_REFUSED")),
            str(detail.get("message") or f"the connector refused the retrieval ({status})"),
        )

    def _root_id(self, tenant_id: str, file: DownloadFile) -> str:
        for loc in self._repo.list_locations(tenant_id, file.asset_id):
            if loc.get("location_id") == file.location_id:
                return str(loc.get("root_id") or "")
        return ""
