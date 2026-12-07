"""Cross-domain tenant-erasure verification — pure domain.

The tenant-deletion cascade fans a ``TenantDeletionRequested`` out to every domain that
holds tenant-scoped data; each erases its data and publishes ``TenantDataErased``
with its ``domain``. The audit domain is the *verifier*: it collects those acks
and confirms every EXPECTED domain acked, so "no cross-domain remnants remain" is
an evidenced result, not an assumption.

Keeping the expected-domain set + the completeness decision here (pure, no AWS)
lets it be unit-tested exhaustively and reused by the worker.
"""

from __future__ import annotations

from dataclasses import dataclass

# Domains that MUST erase + ack for a tenant deletion to be complete. These are
# the domains carrying tenant-scoped data with an erasure subscriber:
#   tenants (the deletion orchestrator's own data) · users · teams ·
#   resources (collections/personal-assets when their backends land) ·
#   audit (this domain) · entities (the tenant's
#   Rekognition face indexes — account-level biometric resources a partition
#   delete cannot reach, so they need their own subscriber and their own ack) ·
#   agents (the tenant's run partition, run store prefix, run
#   archive and cost cold-tier rows, and the AgentCore Memory events/records for
#   its actors — account-level resources a partition delete cannot reach, so the
#   agents deprovision subscriber erases them and acks domain="agents") ·
#   templates (the tenant's installations, import jobs and lineage in the imports
#   table) ·
#   me (the members' preferences: favorites, recents, searches, settings, in the
#   Me table since the Me service got its own) ·
#   pipeline-state (the pipeline state store: every trigger and state row of
#   every pipeline the tenant ever had, deleted ones included, and the overflow
#   objects under pipeline-state/{tenant}/; pipeline. It folds into
#   a "pipelines" domain ack when the pipelines domain's own tenant erasure lands) ·
#   indexes (the tenant's per-tenant content indexes, assets_/entities_/vectors_{t}:
#   the content-index reconciler deletes them on TenantDeletionRequested and acks
#   once per family with domain="indexes").
# Adding a new tenant-scoped domain with an erasure subscriber → add it here so
# verification waits for its ack too.
EXPECTED_ERASURE_DOMAINS: frozenset[str] = frozenset(
    {
        "tenants",
        "users",
        "teams",
        "resources",
        "audit",
        "entities",
        "agents",
        "templates",
        "me",
        "pipeline-state",
        "indexes",
    }
)


@dataclass(frozen=True)
class VerificationOutcome:
    """Result of checking a tenant's erasure acks against the expected set."""

    tenant_id: str
    verified: bool
    acked_domains: tuple[str, ...]
    missing_domains: tuple[str, ...]


def verify_erasure(
    tenant_id: str,
    acked_domains: set[str],
    *,
    expected: frozenset[str] = EXPECTED_ERASURE_DOMAINS,
) -> VerificationOutcome:
    """Decide whether a tenant's cross-domain erasure is complete.

    Verified iff every ``expected`` domain is present in ``acked_domains``. Extra
    acks (a domain not in ``expected``) do not block verification — only missing
    expected domains do.
    """
    missing = expected - acked_domains
    return VerificationOutcome(
        tenant_id=tenant_id,
        verified=not missing,
        acked_domains=tuple(sorted(acked_domains & expected)),
        missing_domains=tuple(sorted(missing)),
    )
