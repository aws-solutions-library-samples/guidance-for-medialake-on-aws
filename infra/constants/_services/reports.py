"""The ``reports`` bucket: one prefix-partitioned home for regenerable query output.

Athena query results (one prefix per cold-tier domain, plus the cost-analytics and
conformed workgroups) and connector sync manifests and completion reports all land
here. None of it is authoritative, so every prefix expires. Isolation between the
writers is the IAM prefix grant, not a bucket boundary: a principal is granted its
own prefix and never ``bucket/*``.

Three expiry rules, one per top-level prefix. There is deliberately no bucket-wide
rule: when two rules cover one object S3 applies the earlier, so a short bucket-wide
expiry would silently cut a longer prefix rule.
"""

from __future__ import annotations

from constants._core import ResourceNames


class Reports:
    """Layout, retention and naming of the ``reports`` bucket."""

    NAME = "reports"

    ATHENA_COLD_PREFIX = "athena-cold/"
    #: The conformed-cold workgroup's results sit beside the per-domain ones.
    ATHENA_COLD_CONFORMED_PREFIX = "athena-cold/conformed/"
    ATHENA_COST_ANALYTICS_PREFIX = "athena-cost-analytics/"
    CONNECTOR_SYNC_PREFIX = "connector-sync/"
    CONNECTOR_SYNC_MANIFESTS_PREFIX = "connector-sync/sync-manifests/"
    CONNECTOR_SYNC_REPORTS_PREFIX = "connector-sync/sync-reports/"

    ATHENA_COLD_EXPIRY_DAYS = 7
    ATHENA_COST_ANALYTICS_EXPIRY_DAYS = 30
    CONNECTOR_SYNC_EXPIRY_DAYS = 30

    @staticmethod
    def bucket_name(resource_prefix: str, environment: str, account_id: str, region: str) -> str:
        """Deterministic bucket name; other stacks resolve the bucket by this."""
        return ResourceNames.bucket_name(
            Reports.NAME, environment, resource_prefix, account_id=account_id, region=region
        )

    @staticmethod
    def athena_cold_domain_prefix(domain: str, purpose: str) -> str:
        """``athena-cold/{domain}/{purpose}/``: one cold-tier workgroup's result location."""
        return f"{Reports.ATHENA_COLD_PREFIX}{domain}/{purpose}/"
