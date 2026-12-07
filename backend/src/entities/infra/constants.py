"""Entities service infra constants.

Traversal guardrails: the derivation-tree
traversal read is bounded server-side. Requests exceeding these caps are
rejected with 400; within-cap traversals that hit the vertex budget degrade
to honest truncation (``truncated: true``) — never a timeout or error.
"""

from __future__ import annotations

#: Hard cap on traversal depth (hops from the seed representation).
TRAVERSAL_MAX_DEPTH = 5

#: Default depth when the caller does not specify one.
TRAVERSAL_DEFAULT_DEPTH = 3

#: Hard cap on the per-request page size (vertices returned per request).
TRAVERSAL_MAX_PAGE_SIZE = 200

#: Default page size when the caller does not specify one.
TRAVERSAL_DEFAULT_PAGE_SIZE = 100
