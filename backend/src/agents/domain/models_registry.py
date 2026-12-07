"""ModelRegistry domain service.

Operators curate model profiles: create, retire and list. A retired
profile is never offered or accepted again, and its providerModelId is
entered by the operator and is not checked against the models catalogue. List
summaries carry the operator-only ``restrictedTenantCount``:
how many tenants leave the profile out of their allowed list, never
which ones.

Pure domain service — a repository and a clock are injected, and the caller's
permission set is passed per call. Zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from shared_utilities import new_prefixed_id

from .errors import FabricError, FabricErrorCode, ForbiddenError
from .models import ModelProfile, ModelStatus

# The operator permission. A dotted
# sub-capability is not implied by its parent, so this exact string is
# required.
PLATFORM_AGENTS_MANAGE = "platform.agents:manage"


class ModelOwnerCheckFailed(ForbiddenError):
    """403 FORBIDDEN: the caller is not an operator."""

    def __init__(self, message: str = "operator permission required") -> None:
        super().__init__(message)


class ModelRepository(Protocol):
    """The slice of persistence ModelRegistryService needs."""

    def get_profile(self, model_profile_id: str) -> ModelProfile | None: ...
    def put_profile(self, profile: ModelProfile) -> None: ...
    def list_profiles(self) -> list[ModelProfile]: ...
    def restricted_counts(self) -> tuple[int, dict[str, int]]: ...


class ModelRegistryService:
    """ModelRegistry domain service."""

    def __init__(self, repository: ModelRepository, *, clock: Callable[[], str]) -> None:
        self._repo = repository
        self._clock = clock

    # ------------------------------------------------------------------
    # writes — operator only
    # ------------------------------------------------------------------

    def create_profile(
        self,
        *,
        display_name: str,
        provider_model_id: str,
        permissions: set[str],
        fallback_provider_model_ids: list[str] | None = None,
        modalities: list[str] | None = None,
        chat: bool = True,
    ) -> ModelProfile:
        self._require_operator(permissions)
        profile = ModelProfile(
            model_profile_id=new_prefixed_id("mp"),
            display_name=display_name,
            provider_model_id=provider_model_id,
            fallback_provider_model_ids=fallback_provider_model_ids or [],
            modalities=modalities or [],
            chat=chat,
            status=ModelStatus.ACTIVE,
            version=1,
        )
        self._repo.put_profile(profile)
        return profile

    def update_profile(
        self,
        model_profile_id: str,
        *,
        permissions: set[str],
        display_name: str | None = None,
        fallback_provider_model_ids: list[str] | None = None,
        modalities: list[str] | None = None,
        chat: bool | None = None,
    ) -> ModelProfile:
        """ModelProfilePatch, operator only. providerModelId is fixed."""
        self._require_operator(permissions)
        profile = self._repo.get_profile(model_profile_id)
        if profile is None:
            raise FabricError(FabricErrorCode.MODEL_NOT_ALLOWED, "unknown model profile")
        if profile.status is ModelStatus.RETIRED:
            raise FabricError(FabricErrorCode.MODEL_NOT_ALLOWED, "a retired profile is not changed")
        changes: dict[str, Any] = {"version": profile.version + 1}
        if display_name is not None:
            changes["display_name"] = display_name
        if fallback_provider_model_ids is not None:
            changes["fallback_provider_model_ids"] = list(fallback_provider_model_ids)
        if modalities is not None:
            changes["modalities"] = list(modalities)
        if chat is not None:
            changes["chat"] = chat
        updated = profile.model_copy(update=changes)
        self._repo.put_profile(updated)
        return updated

    def retire_profile(self, model_profile_id: str, *, permissions: set[str]) -> ModelProfile:
        self._require_operator(permissions)
        profile = self._repo.get_profile(model_profile_id)
        if profile is None:
            raise FabricError(FabricErrorCode.MODEL_NOT_ALLOWED, "unknown model profile")
        if profile.status is ModelStatus.RETIRED:
            return profile
        # A retired profile is kept but never offered or accepted again.
        retired = profile.model_copy(
            update={"status": ModelStatus.RETIRED, "version": profile.version + 1}
        )
        self._repo.put_profile(retired)
        return retired

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    def offered_profiles(self) -> list[ModelProfile]:
        """Active chat profiles — what chat options may offer."""
        return [p for p in self._repo.list_profiles() if p.status is ModelStatus.ACTIVE and p.chat]

    def list_summaries(self, *, permissions: set[str]) -> list[dict[str, Any]]:
        """List items.

        Operators (platform.agents:manage) also get ``restricted_tenant_count``
        per profile: tenants-with-a-list minus tenants whose list names
        the profile. No route names the tenants.
        """
        is_operator = PLATFORM_AGENTS_MANAGE in permissions
        tenants_with_list, in_list = self._repo.restricted_counts() if is_operator else (0, {})
        items: list[dict[str, Any]] = []
        for p in self._repo.list_profiles():
            item: dict[str, Any] = {
                "model_profile_id": p.model_profile_id,
                "display_name": p.display_name,
                "provider_model_id": p.provider_model_id,
                "chat": p.chat,
                "status": p.status.value,
            }
            if is_operator:
                item["restricted_tenant_count"] = tenants_with_list - in_list.get(
                    p.model_profile_id, 0
                )
            items.append(item)
        return items

    # ------------------------------------------------------------------
    # internal
    # ------------------------------------------------------------------

    @staticmethod
    def _require_operator(permissions: set[str]) -> None:
        if PLATFORM_AGENTS_MANAGE not in permissions:
            raise ModelOwnerCheckFailed()
