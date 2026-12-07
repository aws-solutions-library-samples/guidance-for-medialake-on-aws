"""Where an AWS Deep Learning Container digest is pullable.

A package may run a DLC image by ``uri`` instead of building one. The uri names one regional
registry; a member in another region pulls the same digest from that region's DLC registry,
which only works where the digest exists there. ``dlc-digests.yaml`` (beside the packages)
records those regions. A region it does not list is ``DLC_DIGEST_UNRESOLVED``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .errors import ErrorCode, PlacementError
from .packages import default_packages_root

__all__ = [
    "DLC_ACCOUNTS",
    "DLC_DIGESTS_FILE",
    "DlcDigests",
    "dlc_parts",
    "load_dlc_digests",
]

DLC_DIGESTS_FILE = "dlc-digests.yaml"
#: The DLC registries a package may name (``build_resolver.ALLOWED_DLC_ACCOUNTS``).
DLC_ACCOUNTS = frozenset({"763104351884", "683313688378"})
_URI = re.compile(
    r"^(?P<account>\d{12})\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com(?P<cn>\.cn)?"
    r"/(?P<repository>[^@\s]+)@(?P<digest>sha256:[0-9a-f]{64})$"
)


def dlc_parts(uri: str) -> dict[str, str] | None:
    """``{account, region, repository, digest}`` of a DLC uri, or None for any other image."""
    m = _URI.match(uri)
    if m is None or m.group("account") not in DLC_ACCOUNTS:
        return None
    return {k: m.group(k) for k in ("account", "region", "repository", "digest")}


@dataclass(frozen=True)
class DlcDigests:
    #: ``(account, repository, digest)`` → the regions where it is pullable.
    regions: dict[tuple[str, str, str], frozenset[str]]

    def regional_uri(self, uri: str, region: str) -> str:
        """The uri of the same DLC digest in ``region``; refused when it is not resolved there.

        A non-DLC uri, or one already in ``region``, is returned unchanged.
        """
        parts = dlc_parts(uri)
        if parts is None or parts["region"] == region:
            return uri
        key = (parts["account"], parts["repository"], parts["digest"])
        if region not in self.regions.get(key, frozenset()):
            raise PlacementError(
                ErrorCode.DLC_DIGEST_UNRESOLVED,
                f"{parts['repository']}@{parts['digest'][:19]}… is not resolved in {region} "
                f"({DLC_DIGESTS_FILE})",
            )
        return (
            f"{parts['account']}.dkr.ecr.{region}.amazonaws.com/"
            f"{parts['repository']}@{parts['digest']}"
        )


def _parse(data: object) -> DlcDigests:
    if not isinstance(data, dict) or data.get("kind") != "DlcDigests":
        raise ValueError(f"{DLC_DIGESTS_FILE}: expected kind DlcDigests")
    out: dict[tuple[str, str, str], frozenset[str]] = {}
    for row in data.get("images") or []:
        key = (str(row["account"]), str(row["repository"]), str(row["digest"]))
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", key[2]):
            raise ValueError(f"{DLC_DIGESTS_FILE}: {key[1]} digest {key[2]!r} is not a sha256")
        out[key] = frozenset(str(r) for r in row.get("regions") or [])
    return DlcDigests(out)


@lru_cache(maxsize=4)
def load_dlc_digests(path: Path | None = None) -> DlcDigests:
    """The bundled (or checkout) ``dlc-digests.yaml``; empty when there is none."""
    target = path or default_packages_root() / DLC_DIGESTS_FILE
    if not target.is_file():
        return DlcDigests({})
    return _parse(yaml.safe_load(target.read_text(encoding="utf-8")))
