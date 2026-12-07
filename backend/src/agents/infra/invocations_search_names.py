"""Stream names for the agent invocations fast tier, for the API side.

A separate tiny module so the API can name the read alias without importing the
worker package. The worker's ``invocations_mappings`` pulls in the shared index builder
and, through it, the whole mapping — none of which a reader needs, and importing a worker
from the API is the coupling the domain layout exists to avoid.

Derived from the same ``InvocationStreamNames`` prefix the worker uses, so the two cannot
disagree about which stream to write and which to read. A test pins that.
"""

from __future__ import annotations

from shared_utilities.invocation_index import InvocationStreamNames

__all__ = [
    "INVOCATIONS_PATTERN",
    "INVOCATIONS_READ_ALIAS",
    "INVOCATIONS_WRITE_ALIAS",
    "STREAM",
]

#: Must match ``agents.workers.invocations_indexer.invocations_mappings.STREAM``.
STREAM = InvocationStreamNames(prefix="ml-agent-invocations")

INVOCATIONS_PATTERN = STREAM.pattern
#: The READ alias spans every index in the stream. The write alias points at exactly one
#: — the current rollover target — so reading it would lose history at every rollover.
INVOCATIONS_READ_ALIAS = STREAM.read_alias
INVOCATIONS_WRITE_ALIAS = STREAM.write_alias
