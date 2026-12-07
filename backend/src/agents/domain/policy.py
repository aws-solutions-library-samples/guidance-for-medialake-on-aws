"""PolicyService domain service.

A tenant with no saved policy uses fixed defaults, and the four owner
switches are off on a new tenant. Only a tenant admin saves, and every
save is versioned with an If-Match guard. The allowed-models list
decides which models agent chat may use; null means every active chat profile.
Turning memory off is a stored flag; it is read live here.

Pure domain service — a repository, a clock and an active-chat-model lookup are
injected, and the caller's permission set is passed per call. Zero AWS imports.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from .errors import FabricError, FabricErrorCode, ForbiddenError, SharedErrorCode
from .models import ApprovalNeed, EffectClass, EntitlementRestriction, TenantAgentPolicy

# The tenant-admin permission.
AGENTS_MANAGE = "agents:manage"

# The owner/kind switch field names on the tenant policy.
_SWITCH_FIELDS = {
    ("user", "servers"): "user_servers_allowed",
    ("team", "servers"): "team_servers_allowed",
    ("user", "skills"): "user_skills_allowed",
    ("team", "skills"): "team_skills_allowed",
}


class PolicyOwnerCheckFailed(ForbiddenError):
    """403 FORBIDDEN: the caller is not a tenant admin."""

    def __init__(self, message: str = "tenant admin permission required") -> None:
        super().__init__(message)


class PolicyConflict(FabricError):
    """409 POLICY_CONFLICT — If-Match is not the current policyVersion.

    Carries the current policy in ``current`` for ``error.details.current``.
    """

    def __init__(self, current: TenantAgentPolicy) -> None:
        self.current = current
        super().__init__(
            FabricErrorCode.POLICY_CONFLICT,
            "policy version conflict",
            details={"current": current},
        )


class PolicyInvalid(FabricError):
    """422 — a saved policy or restriction must be valid."""

    def __init__(self, message: str, *, field: str, **details: Any) -> None:
        super().__init__(
            SharedErrorCode.UNPROCESSABLE_ENTITY, message, details={"field": field, **details}
        )
        self.field = field


#: The UI actions an agent may propose with their default
#: mode. [assumption: the list is the browser's ResponseActionType
#: set; navigation and filters run at once, changes ask first.]
UI_ACTIONS: dict[str, str] = {
    "navigate": "auto",
    "apply_search_filter": "auto",
    "set_filter": "auto",
    "update_selection": "auto",
    "select_rows": "auto",
    "open_drawer": "auto",
    "save_media_result": "confirm",
    "apply_canvas_change_set": "confirm",
    "bulk_tag": "confirm",
    "create_workflow": "confirm",
    "trigger_pipeline": "confirm",
    "run_workflow": "confirm",
}
UI_ACTION_MODES = frozenset({"auto", "confirm", "interrupt"})


def ui_action_mode(policy: TenantAgentPolicy, action_key: str) -> str:
    """The tenant's mode for the action, else its default."""
    return policy.ui_action_modes.get(action_key) or UI_ACTIONS.get(action_key, "confirm")


def ui_action_list() -> list[dict[str, str]]:
    """The actions uiActionModes may set."""
    return [{"actionKey": k, "defaultMode": v} for k, v in sorted(UI_ACTIONS.items())]


def needs_approval(policy: TenantAgentPolicy, *, effect_class: str, approval_need: str) -> bool:
    """Always pauses; never does not; policy follows the tenant's list."""
    need = ApprovalNeed(approval_need)
    if need is ApprovalNeed.ALWAYS:
        return True
    if need is ApprovalNeed.NEVER:
        return False
    return EffectClass(effect_class) in policy.approval_required_actions


def changed_fields(before: TenantAgentPolicy, after: TenantAgentPolicy) -> list[str]:
    """The fields a save changed, for TenantAgentPolicyUpdated."""
    skip = {"policy_version", "updated_by", "updated_at"}
    old, new = before.model_dump(), after.model_dump()
    return sorted(k for k in new if k not in skip and old.get(k) != new.get(k))


class PolicyRepository(Protocol):
    def get_policy(self, tenant_id: str) -> TenantAgentPolicy | None: ...
    def put_policy(self, policy: TenantAgentPolicy) -> None: ...


class ActiveChatModelLookup(Protocol):
    def active_chat_profile_ids(self) -> list[str]: ...


class PolicyService:
    """TenantAgentPolicy domain service."""

    def __init__(
        self,
        repository: PolicyRepository,
        *,
        clock: Callable[[], str],
        models: ActiveChatModelLookup,
        keep_teams: Callable[[str, list[str]], list[str]] | None = None,
        external_catalog: Any = None,
    ) -> None:
        #: The tenant's entitled Media Lake tool ids and available agent
        #: ids (``entitled_tool_ids(tenant)``, ``available_agent_ids(tenant)``).
        self._external_catalog = external_catalog
        self._repo = repository
        self._clock = clock
        self._models = models
        #: The teams domain's keep-existing-teams; raises 503
        #: when it cannot answer. None skips the check (no team ids to check).
        self._keep_teams = keep_teams

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    def get_effective_policy(self, tenant_id: str) -> TenantAgentPolicy:
        """The saved policy, or the fixed defaults before the first save.

        The model's field defaults encode the default policy exactly, so an unsaved tenant
        gets a default-constructed policy with policyVersion 0.
        """
        saved = self._repo.get_policy(tenant_id)
        if saved is not None:
            return saved
        return TenantAgentPolicy(tenant_id=tenant_id, policy_version=0)

    def allowed_model_profile_ids(self, tenant_id: str) -> list[str]:
        """The models agent chat may use.

        null (unset) means every active chat profile; else the saved list.
        """
        policy = self.get_effective_policy(tenant_id)
        if policy.allowed_model_profile_ids is None:
            return self._models.active_chat_profile_ids()
        return list(policy.allowed_model_profile_ids)

    def model_allowed(self, tenant_id: str, model_profile_id: str) -> bool:
        return model_profile_id in self.allowed_model_profile_ids(tenant_id)

    def owner_kind_allowed(self, tenant_id: str, owner: str, kind: str) -> bool:
        """Whether a user/team may own servers/skills of this kind."""
        field = _SWITCH_FIELDS.get((owner, kind))
        if field is None:
            return False
        return bool(getattr(self.get_effective_policy(tenant_id), field))

    # ------------------------------------------------------------------
    # write — tenant admin only, versioned with If-Match
    # ------------------------------------------------------------------

    def save_policy(
        self,
        tenant_id: str,
        changes: dict[str, Any],
        *,
        if_match: int,
        permissions: set[str],
        updated_by: str,
    ) -> TenantAgentPolicy:
        if AGENTS_MANAGE not in permissions:
            raise PolicyOwnerCheckFailed()

        current = self.get_effective_policy(tenant_id)
        if if_match != current.policy_version:
            raise PolicyConflict(current)
        changes = self._validated(tenant_id, changes)

        updated = current.model_copy(
            update={
                **changes,
                "policy_version": current.policy_version + 1,
                "updated_by": updated_by,
                "updated_at": self._clock(),
            }
        )
        self._repo.put_policy(updated)
        return updated

    def save_policy_changes(
        self,
        tenant_id: str,
        changes: dict[str, Any],
        *,
        if_match: int,
        permissions: set[str],
        updated_by: str,
    ) -> tuple[TenantAgentPolicy, list[str]]:
        """``save_policy`` and the fields it changed, for the event."""
        before = self.get_effective_policy(tenant_id)
        after = self.save_policy(
            tenant_id, changes, if_match=if_match, permissions=permissions, updated_by=updated_by
        )
        return after, changed_fields(before, after)

    # ------------------------------------------------------------------
    # validation
    # ------------------------------------------------------------------

    def _external_clients(self, tenant_id: str, raw: Any) -> Any:
        """ExternalClients' tools must be entitled to the tenant,
        its agents available, and its cap registered permissions."""
        from shared_utilities.permissions import ACTIONS, RESOURCES

        from .models import ExternalClientSettings

        if not isinstance(raw, dict):
            raise PolicyInvalid("externalClients must be an object", field="externalClients")
        enabled = raw.get("enabled", False)
        if not isinstance(enabled, bool):
            raise PolicyInvalid("enabled must be true or false", field="externalClients.enabled")

        def strings(key: str, api: str) -> list[str]:
            value = raw.get(key) or []
            if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
                raise PolicyInvalid(f"{api} must be a list of ids", field=f"externalClients.{api}")
            return list(dict.fromkeys(value))

        tools = strings("allowed_tool_ids", "allowedToolIds")
        agents = strings("allowed_agent_ids", "allowedAgentIds")
        catalog = self._external_catalog
        if tools and catalog is not None:
            unknown = sorted(set(tools) - set(catalog.entitled_tool_ids(tenant_id)))
            if unknown:
                raise PolicyInvalid(
                    "allowedToolIds names a tool not entitled to the tenant",
                    field="externalClients.allowedToolIds",
                    ids=unknown,
                )
        if agents and catalog is not None:
            unknown = sorted(set(agents) - set(catalog.available_agent_ids(tenant_id)))
            if unknown:
                raise PolicyInvalid(
                    "allowedAgentIds names an agent not available to the tenant",
                    field="externalClients.allowedAgentIds",
                    ids=unknown,
                )
        cap = raw.get("permission_cap")
        if cap is not None:
            cap = strings("permission_cap", "permissionCap")

            def registered(p: str) -> bool:
                resource, _, action = p.partition(":")
                return bool(action) and resource in RESOURCES and action in ACTIONS

            unknown = sorted(p for p in cap if not registered(p))
            if unknown:
                raise PolicyInvalid(
                    "permissionCap names a permission that is not registered",
                    field="externalClients.permissionCap",
                    ids=unknown,
                )
        return ExternalClientSettings(
            enabled=enabled, allowed_tool_ids=tools, allowed_agent_ids=agents, permission_cap=cap
        )

    def _validated(self, tenant_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        out = dict(changes)
        if "external_clients" in out:
            out["external_clients"] = self._external_clients(tenant_id, out["external_clients"])
        if "approval_required_actions" in out:
            try:
                out["approval_required_actions"] = [
                    EffectClass(v) for v in out["approval_required_actions"] or []
                ]
            except ValueError as exc:
                raise PolicyInvalid(
                    "approvalRequiredActions holds a value that is not an effect class",
                    field="approvalRequiredActions",
                ) from exc
        if out.get("high_cost_run_threshold") is not None:
            try:
                threshold = Decimal(str(out["high_cost_run_threshold"]))
            except InvalidOperation as exc:
                raise PolicyInvalid(
                    "highCostRunThreshold is not a number", field="highCostRunThreshold"
                ) from exc
            if threshold < 0:
                raise PolicyInvalid(
                    "highCostRunThreshold must not be negative", field="highCostRunThreshold"
                )
            out["high_cost_run_threshold"] = threshold
        if out.get("allowed_model_profile_ids") is not None:
            active = set(self._models.active_chat_profile_ids())
            unknown = sorted(set(out["allowed_model_profile_ids"]) - active)
            if unknown:
                raise PolicyInvalid(
                    "allowedModelProfileIds names a profile that is not an active chat profile",
                    field="allowedModelProfileIds",
                    unknownIds=unknown,
                )
        if "ui_action_modes" in out:
            modes = out["ui_action_modes"] or {}
            bad = sorted(
                k for k, v in modes.items() if k not in UI_ACTIONS or v not in UI_ACTION_MODES
            )
            if bad:
                raise PolicyInvalid(
                    "uiActionModes names an unknown UI action or mode",
                    field="uiActionModes",
                    keys=bad,
                )
        if out.get("unattended_approver_team_ids"):
            self._require_teams(
                tenant_id, list(out["unattended_approver_team_ids"]), "unattendedApproverTeamIds"
            )
        return out

    def _require_teams(self, tenant_id: str, team_ids: list[str], field: str) -> None:
        if self._keep_teams is None:
            return
        kept = set(self._keep_teams(tenant_id, team_ids))  # a teams failure raises 503
        unknown = [t for t in team_ids if t not in kept]
        if unknown:
            raise PolicyInvalid(
                "a listed team does not exist in the tenant", field=field, unknownTeamIds=unknown
            )

    # ------------------------------------------------------------------
    # entitlement restrictions
    # ------------------------------------------------------------------

    def list_restrictions(self, tenant_id: str) -> list[EntitlementRestriction]:
        return sorted(
            self._repo.list_restrictions(tenant_id), key=lambda r: (r.item_type, r.item_id)
        )

    def put_restriction(
        self,
        tenant_id: str,
        *,
        item_type: str,
        item_id: str,
        allowed_team_ids: list[str],
        permissions: set[str],
        updated_by: str,
    ) -> EntitlementRestriction:
        """Replace the restriction for one item (idempotent by item)."""
        if AGENTS_MANAGE not in permissions:
            raise PolicyOwnerCheckFailed()
        if item_type not in ("server", "skill"):
            raise PolicyInvalid("itemType is server or skill", field="itemType")
        if not item_id:
            raise PolicyInvalid("itemId is required", field="itemId")
        teams = list(dict.fromkeys(allowed_team_ids or []))
        if not teams:
            raise PolicyInvalid("allowedTeamIds needs at least one team", field="allowedTeamIds")
        self._require_teams(tenant_id, teams, "allowedTeamIds")
        restriction = EntitlementRestriction(
            tenant_id=tenant_id,
            item_type=item_type,
            item_id=item_id,
            allowed_team_ids=teams,
            updated_by=updated_by,
            updated_at=self._clock(),
        )
        self._repo.put_restriction(restriction)
        return restriction
