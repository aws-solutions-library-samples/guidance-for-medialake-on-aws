"""Export job execution: page the index, write one file, flip the job record.

Pure orchestration over two injected adapters (the OpenSearch pager and the S3
writer) so the paging/formatting/ceiling logic is unit-testable without either.
"""

import csv
import io
import json
from collections.abc import Callable, Iterator
from typing import Any

#: Hard row ceiling per export (design decision: 50k rows). Past it the file is
#: cut and the job records ``truncated=True`` so the UI can say so.
MAX_EXPORT_ROWS = 50_000

#: Index page size while exporting. Bounded by OpenSearch's default 10k window
#: per page; 1k keeps each response small enough to stream through memory.
PAGE_SIZE = 1_000

#: CSV columns, in order. The flattened semantic fields first (what a reader
#: scans for), the envelope after, the raw payload last.
CSV_COLUMNS = (
    "timestamp",
    "severity",
    "actor_id",
    "actor_label",
    "actor_type",
    "action_type",
    "resource_type",
    "resource_id",
    "resource_label",
    "summary",
    "detail_type",
    "source",
    "tenant_id",
    "event_id",
    "detail",
)


def iter_rows(
    fetch_page: Callable[[list | None], tuple[list[dict[str, Any]], list | None]],
    stats: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    """Every matching document, oldest-page-last, up to ``MAX_EXPORT_ROWS``.

    ``fetch_page(search_after)`` returns ``(docs, next_search_after)``;
    ``next_search_after=None`` ends the stream. When the ceiling stops the
    stream, ``stats["truncated"]`` records whether a row was actually left
    behind — a result of exactly ``MAX_EXPORT_ROWS`` is complete, not cut.
    """
    emitted = 0
    search_after: list | None = None
    while True:
        docs, search_after = fetch_page(search_after)
        for position, doc in enumerate(docs):
            yield doc
            emitted += 1
            if emitted >= MAX_EXPORT_ROWS:
                more = position + 1 < len(docs)
                if not more and search_after is not None:
                    next_docs, _ = fetch_page(search_after)
                    more = bool(next_docs)
                if stats is not None:
                    stats["truncated"] = more
                return
        if search_after is None or not docs:
            return


def render_csv(rows: Iterator[dict[str, Any]]) -> tuple[bytes, int]:
    """The CSV body and its row count. ``detail`` is serialized JSON in one cell."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    count = 0
    for row in rows:
        record = {col: row.get(col, "") for col in CSV_COLUMNS}
        record["detail"] = json.dumps(row.get("detail", {}), default=str)
        writer.writerow(record)
        count += 1
    return buffer.getvalue().encode("utf-8"), count


def render_ndjson(rows: Iterator[dict[str, Any]]) -> tuple[bytes, int]:
    """The NDJSON body (one full document per line) and its row count."""
    buffer = io.StringIO()
    count = 0
    for row in rows:
        buffer.write(json.dumps(row, default=str))
        buffer.write("\n")
        count += 1
    return buffer.getvalue().encode("utf-8"), count


RENDERERS: dict[str, Callable[[Iterator[dict[str, Any]]], tuple[bytes, int]]] = {
    "csv": render_csv,
    "ndjson": render_ndjson,
}

CONTENT_TYPES = {"csv": "text/csv", "ndjson": "application/x-ndjson"}
