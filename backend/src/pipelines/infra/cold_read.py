"""Cold-tier read gateway.

Resolves a direct reference to a cold (archived) execution: the durable
cold-pointer → a synchronous S3 Tables fetch → a read-only record. The tenant
predicate is derived from the authenticated caller (never solely the pointer,
which is verify-match only). Because parent EXEC# and child STEP# items
archive as separate, out-of-order REMOVEs, the pointer's existence does NOT
imply every step row is archived — the read tolerates and SIGNALS a partially-
assembled record via ``complete``/``partial`` flags rather than fronting it as
whole.

Cold reads are read-only: no re-drive, no live. Interactive archive search is
out of v1 (this is direct-reference resolution only).
"""

from __future__ import annotations

from typing import Any, Protocol


class ColdFetcher(Protocol):
    """Synchronous cold-store fetch by natural-key location."""

    def fetch_execution(self, location: dict[str, Any]) -> dict[str, Any] | None: ...

    def fetch_steps(self, location: dict[str, Any]) -> list[dict[str, Any]]: ...


class ColdReadResult:
    """A resolved cold execution + completeness signal (read-only)."""

    def __init__(
        self,
        execution: dict[str, Any],
        steps: list[dict[str, Any]],
        *,
        expected_step_count: int | None,
    ) -> None:
        self.execution = execution
        self.steps = steps
        self.expected_step_count = expected_step_count
        self.read_only = True

    @property
    def complete(self) -> bool:
        """True when all expected step rows are present in the cold tier."""
        if self.expected_step_count is None:
            return True
        return len(self.steps) >= self.expected_step_count

    @property
    def partial(self) -> bool:
        return not self.complete

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.execution)
        data["steps"] = self.steps
        data["_cold"] = True
        data["_read_only"] = True
        data["_complete"] = self.complete
        return data


class ColdReadError(Exception):
    """Raised when a cold reference cannot be resolved for the caller."""


def resolve_cold_execution(
    tenant_id: str,
    execution_id: str,
    *,
    cold_pointer: dict[str, Any] | None,
    fetcher: ColdFetcher,
) -> ColdReadResult | None:
    """Resolve a cold execution by direct reference.

    Returns None when no cold-pointer exists (the reference is unknown).
    Raises ColdReadError on a tenant mismatch (defence-in-depth; the caller's
    tenant is authoritative) or when the pointer resolves to no record.
    """
    if cold_pointer is None:
        return None

    # Tenant is derived from the authenticated caller; the pointer's tenant is a
    # verify-match only, never the sole source.
    pointer_tenant = cold_pointer.get("tenant_id")
    if pointer_tenant and pointer_tenant != tenant_id:
        raise ColdReadError("cold-pointer tenant mismatch")

    location = cold_pointer.get("cold_location") or {}
    execution = fetcher.fetch_execution(location)
    if execution is None:
        raise ColdReadError(f"cold record {execution_id} not found at pointer location")

    steps = fetcher.fetch_steps(location)
    expected = cold_pointer.get("expected_step_count")
    return ColdReadResult(
        execution,
        steps,
        expected_step_count=int(expected) if expected is not None else None,
    )
