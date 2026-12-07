"""Asset editions — optional pin-sets of representation versions.

An edition is a pure manifest (no bytes) pinning a coherent set of representation
versions by their ids, e.g. ``{rep-master: <versionId>, rep-proxy-720: <versionId>}``.
Most assets never cut one.
"""

from __future__ import annotations

from shared_utilities.time_utils import utc_iso


def create_edition(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    representation_versions: dict[str, str],
    label: str | None,
    user_id: str,
) -> dict:
    """Cut the next edition pinning the given {representation_id: version_id} set.

    Raises:
        ValueError: a pinned representation/version does not exist.
    """
    for rep_id, version_id in representation_versions.items():
        rep = repo.get_representation(tenant_id, asset_id, rep_id)
        if rep is None:
            raise ValueError(f"representation {rep_id} not found")
        if repo.get_representation_version(tenant_id, asset_id, rep_id, str(version_id)) is None:
            raise ValueError(f"representation {rep_id} has no version {version_id}")

    n = repo.next_edition_number(tenant_id, asset_id)
    edition = {
        "edition_number": n,
        "asset_id": asset_id,
        "label": label,
        "representation_versions": {k: str(v) for k, v in representation_versions.items()},
        "created_at": utc_iso(),
        "created_by": user_id,
    }
    repo.put_edition(tenant_id, asset_id, edition)
    return edition
