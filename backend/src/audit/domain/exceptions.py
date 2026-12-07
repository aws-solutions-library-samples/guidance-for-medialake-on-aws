"""Audit domain exceptions."""


class FgacDenialError(Exception):
    """Non-retryable — raised when OpenSearch returns 403."""


class OpenSearchError(Exception):
    """Retryable — raised for other OpenSearch failures."""
