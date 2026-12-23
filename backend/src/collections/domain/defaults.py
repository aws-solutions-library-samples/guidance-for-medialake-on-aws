"""Stand-ins for the collaborators whose tickets have not landed — pure Python.

Each is replaced by wiring, not by editing the service: the purge scheduler by the delete and
purge ticket, counts by the items ticket, favorites by the favorites ticket. The system
``default`` type is the one record here that is real: it is what is seeded for a tenant.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from aws_lambda_powertools import Logger
from domain.models import CollectionType
from domain.ports import Counts

logger = Logger(child=True)

DEFAULT_TYPE_ID = "default"
#: ``collections.max_per_tenant`` when a tenant has none stored.
DEFAULT_MAX_COLLECTIONS = 100_000


#: The reference-library system types: a collection of one of these is a voice, a character or a
#: visual style a prompt can reference. ``allowed_media_types`` is what the type's items may be.
#: Each is seeded beside ``default`` and shown only while its tenant flag is on.
LIBRARY_TYPE_SPECS: tuple[dict[str, object], ...] = (
    {
        "type_id": "voice",
        "name": "Voice",
        "description": (
            "A voice: audio samples of one speaker, used by speech models to clone or "
            "select the voice a prompt asks for."
        ),
        "icon": "mic",
        "allowed_media_types": ["audio", "video"],
    },
    {
        "type_id": "character",
        "name": "Character",
        "description": (
            "A character: reference images of one subject, so image and video models "
            "keep the same person or thing across generations."
        ),
        "icon": "user",
        "allowed_media_types": ["image", "video"],
    },
    {
        "type_id": "style",
        "name": "Style",
        "description": "A visual style: reference images whose look a generation should follow.",
        "icon": "palette",
        "allowed_media_types": ["image"],
    },
)
LIBRARY_TYPE_IDS: frozenset[str] = frozenset(str(spec["type_id"]) for spec in LIBRARY_TYPE_SPECS)


def system_library_type(tenant_id: str, type_id: str) -> CollectionType:
    """The system type for one reference library."""
    spec = next(s for s in LIBRARY_TYPE_SPECS if s["type_id"] == type_id)
    return CollectionType(
        tenant_id=tenant_id, is_system=True, created_by="system", updated_by="system", **spec
    )


def system_default_type(tenant_id: str) -> CollectionType:
    """The system ``default`` type every tenant has. It has no block, so its collections carry no metadata."""
    return CollectionType(
        tenant_id=tenant_id,
        type_id=DEFAULT_TYPE_ID,
        name="Default",
        is_system=True,
        created_by="system",
        updated_by="system",
    )


class NoPurgeScheduler:
    """Creates no schedule, for a run without Scheduler settings (local, tests).

    Production wires ``infra.purge_scheduler.SchedulerPurgeScheduler``.
    """

    def schedule(self, tenant_id: str, collection_id: str, run_at: datetime) -> None:  # noqa: ARG002
        logger.warning(
            "No purge scheduler is wired; the deleted collection will not be purged",
            extra={"collection_id": collection_id, "run_at": run_at.isoformat()},
        )

    def cancel(self, tenant_id: str, collection_id: str) -> None:  # noqa: ARG002
        return None


class NoCounts:
    """Reports every count as unavailable."""

    def counts(self, tenant_id: str, collection_ids: Sequence[str]) -> dict[str, Counts]:  # noqa: ARG002
        return {}


class NoFavorites:
    """The caller has no favorites."""

    def collection_ids(self, tenant_id: str, user_id: str) -> list[str]:  # noqa: ARG002
        return []


class DefaultTenantSettings:
    """Tenant-wide grants are allowed (design: ``enabled = true``).

    A stand-in for tests and local runs. The deployed service wires
    ``infra.tenant_settings.TenantsApiSettings``, which reads the real settings through the
    Tenants API.
    """

    def tenant_wide_grants_allowed(self, tenant_id: str) -> bool:  # noqa: ARG002
        return True

    def max_collections(self, tenant_id: str) -> int:  # noqa: ARG002
        return DEFAULT_MAX_COLLECTIONS


class NoDirectory:
    """An empty directory: the picker lists nobody and no grantee can be checked."""

    def has_user(self, tenant_id: str, user_id: str) -> bool | None:  # noqa: ARG002
        return None

    def has_team(self, tenant_id: str, team_id: str) -> bool | None:  # noqa: ARG002
        return None

    def users(self, tenant_id: str) -> tuple[list[dict[str, str]], bool]:  # noqa: ARG002
        return [], False

    def teams(self, tenant_id: str) -> tuple[list[dict[str, str]], bool]:  # noqa: ARG002
        return [], False
