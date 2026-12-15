"""Nodes service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Nodes Service Constants
# =============================================================================


class NodesService:
    """Nodes Service constants for the node registry and catalog."""

    # DynamoDB table name
    NODES_TABLE = "nodes"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.nodes"

    # OpenSearch index name
    OPENSEARCH_INDEX = "nodes"

    # S3 prefix for node manifests: under ``nodes-content/`` in the artifacts bucket, the
    # only prefix the manifest BucketDeployments may prune.
    CONTENT_PREFIX = "nodes-content/nodes/"
    #: Saved subgraphs (`extensions/blocks/`), seeded beside the nodes.
    BLOCKS_PREFIX = "nodes-content/blocks/"

    class SSMPaths:
        """SSM parameter paths for Nodes Service resources."""

        @staticmethod
        def nodes_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for nodes table name."""
            return f"/{resource_prefix}/{environment}/nodes/nodes-table-name"

        @staticmethod
        def nodes_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for nodes table ARN."""
            return f"/{resource_prefix}/{environment}/nodes/nodes-table-arn"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for nodes API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/nodes/api-lambda-arn"
