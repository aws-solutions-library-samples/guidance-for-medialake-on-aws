"""A planned namespace write, handed from the metadata service to the repository.

Pure domain code — no AWS imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["ANY_ALIAS", "NO_LATEST", "MetadataWrite"]

#: ``MetadataWrite.expected_latest`` value for a namespace whose alias is
#: overwritten unconditionally (non-versioned simple writes).
ANY_ALIAS: Any = object()

#: ``MetadataWrite.expected_latest`` value for an alias row that exists but carries
#: no ``latest`` pointer (a value written without a version over a namespace that
#: still has stored versions). The write requires the row to still have none.
NO_LATEST: Any = object()


@dataclass
class MetadataWrite:
    """One namespace's change, planned by ``domain.metadata_service``.

    ``alias`` is the full alias row after the write, including ``production_value``
    when the namespace has a production value. ``expected_latest`` is the alias's
    ``latest`` the plan was made from (``None``: the alias must not exist yet;
    ``NO_LATEST``: the alias exists without a ``latest``); a concurrent writer that
    moved it cancels the write with ``alias:{ns}``.
    """

    namespace: str
    alias: dict[str, Any]
    expected_latest: Any = None
    version: int | None = None
    record: dict[str, Any] | None = None
    kind: str = "metadata.written"
    from_version: int | None = None
    to_version: int | None = None
    details: dict[str, Any] | None = None
    #: Domain events for this namespace change, committed with it and relayed.
    events: list[Any] = field(default_factory=list)
