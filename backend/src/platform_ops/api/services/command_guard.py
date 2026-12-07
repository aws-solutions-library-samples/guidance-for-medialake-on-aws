"""Security guard: classify console commands as read vs mutation.

This module is the security-critical core of the service console. It decides
whether a free-form OpenSearch REST request or a Neptune openCypher query would
change cluster/graph state or data. It is intentionally pure and
dependency-free (only the standard library) so it can be exhaustively
unit-tested in isolation.

The classification is conservative: when intent is ambiguous the command is
treated as a mutation (fail closed). This is a defense-in-depth layer ON TOP OF
the IAM/FGAC ceiling — the console execution role has no write permissions by
default, so a mis-classification cannot actually mutate data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "CommandClassification",
    "classify_neptune_query",
    "classify_opensearch_request",
    "normalize_os_path",
]


@dataclass(frozen=True)
class CommandClassification:
    """Result of classifying a console command."""

    is_mutation: bool
    reason: str
    normalized_path: str = ""


# ---------------------------------------------------------------------------
# OpenSearch
# ---------------------------------------------------------------------------

_READ_METHODS = frozenset({"GET", "HEAD"})
_MUTATION_METHODS = frozenset({"PUT", "DELETE", "PATCH"})

# Endpoints that are read-only even though they are invoked with POST.
_OS_READ_POST_ENDPOINTS = frozenset(
    {
        "_search",
        "_count",
        "_msearch",
        "_mget",
        "_analyze",
        "_field_caps",
        "_explain",
        "_validate",
        "_search_shards",
        "_rank_eval",
        "_terms_enum",
        "_render",  # _render/template
        "_scripts_painless_execute",
    }
)

# Path segments that always indicate a mutation (even via POST).
_OS_WRITE_SEGMENTS = frozenset(
    {
        "_bulk",
        "_doc",
        "_create",
        "_update",
        "_update_by_query",
        "_delete_by_query",
        "_reindex",
        "_close",
        "_open",
        "_clone",
        "_shrink",
        "_split",
        "_rollover",
        "_forcemerge",
        "_flush",
        "_refresh",
        "_cache",
        "_freeze",
        "_unfreeze",
        "_settings",
        "_mapping",
        "_aliases",
        "_alias",
        "_template",
        "_index_template",
        "_component_template",
        "_snapshot",
        "_restore",
        "_security",
        "_plugins",
        "_ingest",
        "_scripts",
        "_cluster",
    }
)


def normalize_os_path(path: str) -> str:
    """Normalize and validate an OpenSearch request path.

    Strips surrounding whitespace and leading slashes, and rejects any path
    that tries to escape the configured domain (absolute URLs, protocol-relative
    paths, or ``..`` traversal).

    Returns:
        The normalized path (no leading slash, query string preserved).

    Raises:
        ValueError: If the path is empty or attempts to override the host.
    """
    candidate = (path or "").strip()
    if not candidate:
        raise ValueError("path is required")
    if "://" in candidate or candidate.startswith("//"):
        raise ValueError("path must be relative to the OpenSearch domain")
    candidate = candidate.lstrip("/")
    path_only = candidate.split("?", 1)[0]
    if ".." in path_only.split("/"):
        raise ValueError("path must not contain '..'")
    return candidate


def classify_opensearch_request(method: str, path: str) -> CommandClassification:
    """Classify an OpenSearch REST request as read-only or mutating."""
    normalized = normalize_os_path(path)
    verb = (method or "").strip().upper()
    path_only = normalized.split("?", 1)[0]
    segments = [segment for segment in path_only.split("/") if segment]

    if verb in _READ_METHODS:
        return CommandClassification(False, f"{verb} is read-only", normalized)

    if verb in _MUTATION_METHODS:
        return CommandClassification(
            True, f"{verb} can modify data, mappings, or cluster state", normalized
        )

    if verb == "POST":
        if any(segment in _OS_WRITE_SEGMENTS for segment in segments):
            return CommandClassification(True, "POST targets a write endpoint", normalized)
        if any(segment in _OS_READ_POST_ENDPOINTS for segment in segments):
            return CommandClassification(False, "POST targets a read endpoint", normalized)
        # POST to a bare index or unknown endpoint can create documents — fail closed.
        return CommandClassification(True, "POST to a non-read endpoint", normalized)

    return CommandClassification(True, f"unsupported method '{verb}'", normalized)


# ---------------------------------------------------------------------------
# Neptune (openCypher)
# ---------------------------------------------------------------------------

_NEPTUNE_MUTATION_RE = re.compile(r"\b(CREATE|MERGE|DELETE|SET|REMOVE|DETACH|DROP)\b")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_SINGLE_QUOTE_RE = re.compile(r"'(?:\\.|[^'\\])*'")
_DOUBLE_QUOTE_RE = re.compile(r'"(?:\\.|[^"\\])*"')


def _strip_neptune_noise(query: str) -> str:
    """Remove comments and string literals so keyword matching is reliable.

    Mutating keywords that appear inside string literals or comments (e.g.
    ``RETURN n WHERE n.note = 'DELETE later'``) must not trip the guard.
    """
    cleaned = _BLOCK_COMMENT_RE.sub(" ", query)
    cleaned = _LINE_COMMENT_RE.sub(" ", cleaned)
    cleaned = _SINGLE_QUOTE_RE.sub(" ", cleaned)
    cleaned = _DOUBLE_QUOTE_RE.sub(" ", cleaned)
    return cleaned


def classify_neptune_query(query: str) -> CommandClassification:
    """Classify an openCypher query as read-only or mutating.

    Raises:
        ValueError: If the query is empty.
    """
    if not query or not query.strip():
        raise ValueError("query is required")

    cleaned = _strip_neptune_noise(query).upper()
    match = _NEPTUNE_MUTATION_RE.search(cleaned)
    if match:
        return CommandClassification(True, f"contains mutating clause '{match.group(1)}'")
    return CommandClassification(False, "read-only query")
