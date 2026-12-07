"""The lifecycle fence: which asset writes each lifecycle state allows.

One table for every Assets API write route that changes something about one asset,
checked before the route runs (``api/handler.py``). It replaces the scattered and
mostly missing per-route checks: before this, only share links refused a hidden
asset, and a trashed or archived asset could still take metadata, representations,
relationships, editions and the rest.

Policy, by route class:

* **edits** (metadata, segments, representations, components, versions, editions,
  relationships, embedding sets, crop, share links, base metadata, comments, reclassify,
  playback links) — ``active`` only;
* **storage facts** (``PATCH …/locations/<id>``) — any state except ``purging``: the
  connector must be able to record that a trashed asset's bytes moved or vanished;
* **erasure redaction** (``POST …/segments/redact``) — ``active``, ``archived`` or
  ``trashed``: erasure obligations do not wait for a restore;
* **lifecycle commands and reads** — not fenced here; the commands validate their
  own transitions (``domain/lifecycle.py``).

Routes not listed are unfenced (collection routes, reads, the lifecycle commands).
A purging asset accepts nothing.
"""

from __future__ import annotations

import re

from domain.lifecycle import LifecycleState

_ACTIVE = frozenset({LifecycleState.ACTIVE})
_NOT_PURGING = frozenset({LifecycleState.ACTIVE, LifecycleState.ARCHIVED, LifecycleState.TRASHED})

#: (method, path pattern under /assets/<asset_id>) → allowed states.
_RULES: tuple[tuple[str, str, frozenset[LifecycleState]], ...] = (
    ("PATCH", r"/locations/[^/]+", _NOT_PURGING),
    ("POST", r"/segments/redact", _NOT_PURGING),
    # Storage placement and retrieval: holds and trash govern
    # deletion, not where the bytes sit, so only a purging asset refuses them.
    ("POST", r"/tier", _NOT_PURGING),
    ("POST", r"/representations/[^/]+/tier", _NOT_PURGING),
    ("POST", r"/representations/[^/]+/retrieve", _NOT_PURGING),
    ("PATCH", r"/classification", _ACTIVE),
    ("PATCH", r"/metadata", _ACTIVE),
    ("POST", r"/metadata/[^/]+/versions/[^/]+/(promote|rollback)", _ACTIVE),
    ("PATCH", r"/representations/[^/]+", _ACTIVE),
    ("POST", r"/representations", _ACTIVE),
    ("POST", r"/representations/[^/]+/components", _ACTIVE),
    ("DELETE", r"/representations/[^/]+/components/[^/]+", _ACTIVE),
    ("POST", r"/representations/[^/]+/versions", _ACTIVE),
    ("POST", r"/representations/[^/]+/versions/[^/]+/restore", _ACTIVE),
    # Merges this asset into another and deletes it; the route also checks the
    # target's state and this asset's holds (domain/link_service.py).
    ("POST", r"/link-as-version", _ACTIVE),
    ("POST", r"/editions", _ACTIVE),
    ("POST", r"/embedding-sets", _ACTIVE),
    ("POST", r"/embedding-sets/[^/]+/finalize", _ACTIVE),
    ("POST", r"/relationships", _ACTIVE),
    ("DELETE", r"/relationships/[^/]+", _ACTIVE),
    ("PUT", r"/thumbnail-crop", _ACTIVE),
    ("DELETE", r"/thumbnail-crop", _ACTIVE),
    ("POST", r"/share-links", _ACTIVE),
    ("PATCH", r"/base", _ACTIVE),
    ("POST", r"/comments", _ACTIVE),
    ("PUT", r"/comments/[^/]+", _ACTIVE),
    ("POST", r"/playback-link", _ACTIVE),
    ("POST", r"/segments", _ACTIVE),
    ("POST", r"/segments/(commit|edit|promote|rollback|review-hold)", _ACTIVE),
)

_COMPILED = tuple(
    (method, re.compile(r"^/assets/(?P<asset_id>[^/]+)" + pattern + r"/?$"), states)
    for method, pattern, states in _RULES
)

#: Literal ``/assets/<x>`` segments that are collection routes, never an asset id.
_COLLECTION_SEGMENTS = frozenset(
    {
        "bulk",
        "by-checksum",
        "by-location",
        "comments",
        "duplicate-review",
        "previews",
        "provenance-declarations",
        "resolve",
    }
)


def fenced_states(method: str, path: str) -> tuple[str, frozenset[LifecycleState]] | None:
    """The asset id and allowed states for a fenced write, or None when unfenced."""
    method = (method or "").upper()
    for rule_method, pattern, states in _COMPILED:
        if rule_method != method:
            continue
        match = pattern.match(path or "")
        if match and match.group("asset_id") not in _COLLECTION_SEGMENTS:
            return match.group("asset_id"), states
    return None
