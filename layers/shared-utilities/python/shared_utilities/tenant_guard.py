"""Repository-level tenant check for DynamoDB partition keys.

``validate_tenant_pk`` is a defense-in-depth guard: it confirms that a partition
key belongs to the expected tenant before a repository reads or writes it.

Routes take the tenant from the caller's token through ``get_current_context()``
(AGENTS.md); there is no route-level tenant decorator.
"""

from __future__ import annotations

import logging

from shared_utilities.exceptions import TenantMismatchError

logger = logging.getLogger(__name__)


def validate_tenant_pk(pk: str, expected_tenant_id: str) -> None:
    """Verify PK contains the expected tenant prefix.

    Repository-level defense-in-depth guard that ensures a DynamoDB
    partition key starts with ``TENANT#{expected_tenant_id}#``.

    Args:
        pk: The DynamoDB partition key to validate.
        expected_tenant_id: The tenant_id that should be embedded in the PK.

    Raises:
        TenantMismatchError: If PK doesn't start with the expected prefix.
    """
    expected_prefix = f"TENANT#{expected_tenant_id}#"
    if not pk.startswith(expected_prefix):
        logger.warning(
            "PK tenant mismatch detected",
            extra={
                "pk": pk,
                "expected_tenant_id": expected_tenant_id,
                "expected_prefix": expected_prefix,
            },
        )
        raise TenantMismatchError(f"PK '{pk}' does not belong to tenant '{expected_tenant_id}'")
