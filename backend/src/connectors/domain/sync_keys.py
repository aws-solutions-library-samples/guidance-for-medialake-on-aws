"""Where a sync job's artifacts live in the shared ``reports`` bucket.

Both prefixes sit under ``connector-sync/``, the one prefix the sync roles are granted
(see ``Reports`` in ``infra/constants/_services/reports.py``, which owns the layout and
the expiry). Keep these in step with it.
"""

MANIFESTS_PREFIX = "connector-sync/sync-manifests"
REPORTS_PREFIX = "connector-sync/sync-reports"


def manifest_base(connector_id: str, job_id: str) -> str:
    """Key prefix of one job's chunk files and manifests."""
    return f"{MANIFESTS_PREFIX}/{connector_id}/{job_id}"


def report_prefix(connector_id: str, job_id: str) -> str:
    """Key prefix S3 Batch Operations writes one job's completion report under."""
    return f"{REPORTS_PREFIX}/{connector_id}/{job_id}"
