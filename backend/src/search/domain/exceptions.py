"""Search domain exceptions (mirrors the audit domain's OpenSearch errors)."""


class FgacDenialError(Exception):
    """Non-retryable — raised when OpenSearch returns 403 (FGAC denial)."""


class OpenSearchError(Exception):
    """Retryable — raised for other (non-FGAC, non-missing-index) failures."""
