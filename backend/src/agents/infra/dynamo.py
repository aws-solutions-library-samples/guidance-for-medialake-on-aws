"""One boto3 DynamoDB resource per thread, shared by every agents repository.

Each repository used to build its own resource, so one request opened a new
connection per repository (about ten for the chat tool reads). A boto3 resource
is not thread-safe, so threads do not share one: each thread keeps its own, and
the parallel reads in ``infra.parallel`` run on a fixed pool of threads.

``reset`` drops every thread's cached resource (tests that start a fresh mock).
"""

from __future__ import annotations

import threading
from typing import Any

import boto3

_local = threading.local()
_generation = 0


def _cache() -> dict[str, Any]:
    if getattr(_local, "generation", None) != _generation:
        _local.generation = _generation
        _local.resource = None
        _local.tables = {}
    return _local.tables


def resource() -> Any:
    """This thread's DynamoDB resource."""
    _cache()
    if _local.resource is None:
        _local.resource = boto3.resource("dynamodb")
    return _local.resource


def table(name: str) -> Any:
    """This thread's Table object for ``name``."""
    tables = _cache()
    found = tables.get(name)
    if found is None:
        found = tables[name] = resource().Table(name)
    return found


def reset() -> None:
    """Drop the cached resources of every thread."""
    global _generation
    _generation += 1
