"""Signals a provider may raise that are outcomes, not failures.

Kept apart from :mod:`search` so a provider never imports the orchestrator.

"""

from __future__ import annotations

__all__ = ["ProviderNoResult"]


class ProviderNoResult(Exception):
    """A provider reporting WHY it has nothing (``file_missing``) without failing."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
