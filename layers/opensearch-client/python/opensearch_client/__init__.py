"""OpenSearch SigV4 client layer for runtime domain Lambdas.

Provides a pre-configured OpenSearch client with IAM SigV4 authentication
and helper functions for bulk indexing and paginated search.

Usage:
    from opensearch_client import get_client, bulk_index, search_with_pagination
"""

__version__ = "1.0.0"

from opensearch_client.client import get_client
from opensearch_client.index_helpers import bulk_index, search_with_pagination

__all__ = ["bulk_index", "get_client", "search_with_pagination"]
