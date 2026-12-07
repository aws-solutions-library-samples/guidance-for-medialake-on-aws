"""Canonical DynamoDB key builders for the connectors single-table layout.

This is the **single source of truth** for connector key derivation. It is packaged
into the ``domain-connectors`` Lambda layer and imported by every writer — the API
repository (``api/repository.py``) and the worker Lambdas (health transition, sync
completion) — so the key strings can never drift between them.

Pure functions only — no AWS imports (domain-layer rule).

INVARIANT (the reason this module exists — see TC-CN-DATA-001): whenever a writer
changes a connector's ``status`` attribute, it MUST also write ``GSI2PK`` using
``status_gsi2pk`` in the same update. GSI2 is the status-filtered index; if ``status``
and ``GSI2PK`` diverge, ``list_connectors(status=...)`` returns stale/incorrect results.
"""

from __future__ import annotations


def connector_pk(tenant_id: str, connector_id: str) -> str:
    """Partition key for a connector item: ``TENANT#{tenant}#CONNECTOR#{id}``."""
    return f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"


def tenant_gsi1pk(tenant_id: str) -> str:
    """GSI1 partition (all connectors for a tenant): ``TENANT#{tenant}``."""
    return f"TENANT#{tenant_id}"


def status_gsi2pk(tenant_id: str, status: str) -> str:
    """GSI2 partition for status-filtered queries: ``TENANT#{tenant}#STATUS#{status}``.

    MUST be written together with any change to the ``status`` attribute.
    """
    return f"TENANT#{tenant_id}#STATUS#{status}"


def type_gsi3pk(tenant_id: str, connector_type: str) -> str:
    """GSI3 partition for type-filtered queries: ``TENANT#{tenant}#TYPE#{type}``."""
    return f"TENANT#{tenant_id}#TYPE#{connector_type}"
