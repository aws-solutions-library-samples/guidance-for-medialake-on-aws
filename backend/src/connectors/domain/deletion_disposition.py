"""Connector-delete disposition summaries.

Maps the as-built delete ``mode`` to an operator-facing summary — the disposition of the
connector's Assets and an explicit warning — for the confirm step. The customer's source
S3 objects are NEVER touched by any disposition (the connectors domain has no delete path
to customer storage); this invariant is surfaced as ``sourceObjectsAffected: False``.

Pure — no I/O. The mode enum is the as-built wire contract
(``keep_assets`` / ``orphan_assets`` / ``archive_assets``); the spec's ``keep``/``archive``/
``delete`` naming + the purge disposition (with delete propagation) are a later reconcile.
"""

from __future__ import annotations

from typing import Any

_SOURCE_SAFE = "Customer source objects are not affected."

#: Per-mode disposition of the connector's Assets. No current mode permanently deletes
#: Assets — they are all retained/detached/archived — so none is destructive to Asset data.
_DISPOSITIONS: dict[str, dict[str, Any]] = {
    "keep_assets": {
        "assetsDisposition": "retained; the connector is detached",
        "destructive": False,
    },
    "orphan_assets": {
        "assetsDisposition": "detached from the connector but retained",
        "destructive": False,
    },
    "archive_assets": {
        "assetsDisposition": "archived (hidden from default views); retained",
        "destructive": False,
    },
}


def disposition_summary(mode: str) -> dict[str, Any]:
    """Return the operator-facing summary for a delete ``mode`` (unknown → safe keep default)."""
    d = _DISPOSITIONS.get(mode) or _DISPOSITIONS["keep_assets"]
    return {
        "mode": mode,
        "destructive": d["destructive"],
        "sourceObjectsAffected": False,
        "assetsDisposition": d["assetsDisposition"],
        "warning": (
            f"The connector will be removed and its Assets {d['assetsDisposition']}. {_SOURCE_SAFE}"
        ),
    }
