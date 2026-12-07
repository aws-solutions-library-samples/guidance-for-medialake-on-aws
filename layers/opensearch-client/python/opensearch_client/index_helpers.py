"""OpenSearch index helper functions for bulk indexing and paginated search."""

import base64
from typing import Any


def bulk_index(
    client: Any,
    index_name: str,
    documents: list[dict[str, Any]],
) -> dict[str, Any]:
    """Bulk index documents into an OpenSearch index.

    Args:
        client: OpenSearch client instance.
        index_name: Target index name.
        documents: List of documents to index.

    Returns:
        The bulk API response.

    Raises:
        RuntimeError: If the bulk response contains errors.
    """
    body: list[dict[str, Any]] = []
    for doc in documents:
        body.append({"index": {"_index": index_name}})
        body.append(doc)

    response = client.bulk(body=body)

    if response.get("errors"):
        raise RuntimeError(f"Bulk indexing errors: {response}")

    return response


def search_with_pagination(
    client: Any,
    index_name: str,
    query: dict[str, Any],
    page_size: int,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Search an OpenSearch index with cursor-based pagination.

    Args:
        client: OpenSearch client instance.
        index_name: Index to search.
        query: OpenSearch query body.
        page_size: Number of results per page.
        cursor: Base64-encoded offset cursor, or None for the first page.

    Returns:
        Tuple of (hits, next_cursor, has_more).
    """
    from_ = 0
    if cursor is not None:
        from_ = int(base64.b64decode(cursor).decode())

    response = client.search(index=index_name, body=query, size=page_size, from_=from_)

    hits = response["hits"]["hits"]
    total = response["hits"]["total"]["value"]
    has_more = (from_ + page_size) < total
    next_cursor = base64.b64encode(str(from_ + page_size).encode()).decode() if has_more else None

    return hits, next_cursor, has_more
