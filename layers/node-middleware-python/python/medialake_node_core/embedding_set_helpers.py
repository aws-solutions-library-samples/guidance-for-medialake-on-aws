"""EmbeddingSet identity helper for node handlers.

The runtime mirror of ``compute_embedding_set_id`` in
``backend/src/assets/domain/embedding_sets.py`` — the two implementations
MUST produce byte-identical ids (the assets service derives the id
server-side on registration; a node that pre-computes it for chunk keys or
logging must land on the SAME set). A conformance vector is pinned in both
test suites.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

__all__ = ["compute_embedding_set_id"]

_SEPARATOR = "\x1f"  # unit separator — platform-wide identity convention


def compute_embedding_set_id(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    version: int | None,
    model_id: str,
    model_version: str,
    sampling: dict[str, Any] | None = None,
) -> str:
    """Deterministic EmbeddingSet identity.

    Derived from the source linkage + model + canonicalized sampling config,
    so re-embedding the same source with the same model/sampling supersedes
    the previous set rather than duplicating it. Any change to model version
    or sampling is a NEW set by construction.
    """
    if not tenant_id or not asset_id or not model_id or not model_version:
        raise ValueError("tenant_id, asset_id, model_id and model_version are required")
    sampling_canonical = json.dumps(sampling or {}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(
        _SEPARATOR.join(
            [
                tenant_id,
                asset_id,
                representation_id or "",
                str(version if version is not None else ""),
                model_id,
                model_version,
                sampling_canonical,
            ]
        ).encode("utf-8")
    ).hexdigest()
    return f"es_{digest[:32]}"
