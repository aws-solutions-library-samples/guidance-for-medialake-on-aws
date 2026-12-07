"""Name-history relay for the schema table stream.

Announces committed ``NAMEREV#`` / ``TOMBSTONE#`` rows as ``ResourceRenamed`` /
``ResourceDeleted`` events. All behaviour lives in
:mod:`shared_utilities.name_history_relay`; this module exists so the worker has
a deployable entry point inside the schema domain.
"""

from __future__ import annotations

from shared_utilities.name_history_relay import handler

__all__ = ["handler"]
