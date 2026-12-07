"""SkillRegistry domain service.

Skills are bodies with immutable versions. A skill version holds
behaviour only and never executable code, and requests tools it cannot grant.
A skill is owned by the platform, the tenant, a team
or a user. The owner check gates create, edit
and retire:

* platform: ``platform.agents:manage``;
* tenant: ``skills:create`` / ``skills:edit`` / ``skills:delete``;
* team: the same permission, and ``agents:manage`` or admin of that team,
  asked of the teams route only when the caller lacks ``agents:manage``;
  a failed lookup raises and never allows;
* user: the same permission, and the caller owns it; a tenant admin may
  also retire it.

Creating and editing a team or user skill also need the tenant switch for that
owner and kind; a retire never does, so a kept skill can always be
removed. Setting the default version rewrites the read-only
``requestedToolIds``. ``visible_to`` and ``entitled`` say who sees a
skill and who may use it.

Pure domain service — a repository and a clock are injected, and the caller's
permission set is passed per call. Zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from shared_utilities import new_prefixed_id

from . import skill_md
from .errors import FabricError, ForbiddenError, NotFoundError, SharedErrorCode, UnprocessableError
from .models import FabricSkill, FabricSkillStatus, FabricSkillVersion, OwnerScope

# Permission names.
PLATFORM_AGENTS_MANAGE = "platform.agents:manage"
SKILLS_CREATE = "skills:create"
SKILLS_EDIT = "skills:edit"
SKILLS_DELETE = "skills:delete"
AGENTS_MANAGE = "agents:manage"

# Keys that signal executable code in a skill version body.
_CODE_KEYS = ("code", "handler", "entrypoint", "script")


class SkillValidationError(UnprocessableError):
    """422 with the failing field: a bad skill or version body."""

    @property
    def field(self) -> str | None:
        return (getattr(self, "details", None) or {}).get("field")


class SkillNameTaken(FabricError):
    """409 CONFLICT: the owner already has a skill of that name (unique per owner)."""

    def __init__(self, message: str) -> None:
        super().__init__(SharedErrorCode.CONFLICT, message, details={"field": "name"})


class SkillOwnerCheckFailed(ForbiddenError):
    """403 FORBIDDEN: the caller fails the owner check."""

    def __init__(self, message: str = "owner check failed") -> None:
        super().__init__(message)


@dataclass(frozen=True)
class SkillCaller:
    """Who is asking: the user, their exact permissions and their token teams."""

    user_id: str = ""
    permissions: set[str] = field(default_factory=set)
    team_ids: list[str] = field(default_factory=list)


def visible_to(skill: FabricSkill, caller: SkillCaller) -> bool:
    """Who sees a skill in the registry.

    Platform and tenant skills are seen by everyone in the tenant, a team skill
    by that team's members, a user skill by its owner. A tenant admin sees all
    of them, so a kept skill can be retired.
    """
    if skill.owner_scope in (OwnerScope.PLATFORM, OwnerScope.TENANT):
        return True
    if AGENTS_MANAGE in caller.permissions:
        return True
    if skill.owner_scope is OwnerScope.TEAM:
        return skill.team_id in caller.team_ids
    return skill.owner_id == caller.user_id


def entitled(
    skill: FabricSkill,
    caller: SkillCaller,
    *,
    owner_kind_allowed: Callable[[str, str], bool],
) -> bool:
    """Whether the caller may use the skill now.

    Only an active skill with a default version, that the caller sees as an
    owner or member (not as an admin), and whose owner switch is on.
    """
    if skill.status is not FabricSkillStatus.ACTIVE or not skill.default_version:
        return False
    if skill.owner_scope in (OwnerScope.PLATFORM, OwnerScope.TENANT):
        return True
    if skill.owner_scope is OwnerScope.TEAM and skill.team_id not in caller.team_ids:
        return False
    if skill.owner_scope is OwnerScope.USER and skill.owner_id != caller.user_id:
        return False
    return owner_kind_allowed(skill.owner_scope.value, "skills")


class SkillRepository(Protocol):
    def get_skill(self, skill_id: str) -> FabricSkill | None: ...
    def put_skill(self, skill: FabricSkill) -> None: ...
    def get_version(self, skill_id: str, version: str) -> FabricSkillVersion | None: ...
    def list_versions(self, skill_id: str) -> list[FabricSkillVersion]: ...
    def put_version(self, version: FabricSkillVersion) -> None: ...
    def tool_known(self, tool_id: str) -> bool: ...
    def list_skills(self) -> list[FabricSkill]: ...


class SkillRegistryService:
    """SkillRegistry domain service (create, publish, assign and retire skills)."""

    def __init__(
        self,
        repository: SkillRepository,
        *,
        clock: Callable[[], str],
        team_admin: Callable[[str, str], bool] | None = None,
        owner_kind_allowed: Callable[[str, str], bool] | None = None,
        prompts: Any = None,  # noqa: ARG002 - skills no longer carry prompt copies
    ) -> None:
        self._repo = repository
        self._clock = clock
        # (team_id, user_id) -> is that user an admin of the team.
        self._team_admin = team_admin or (lambda _team, _user: False)
        # (owner, kind) -> is the tenant switch on. Off by default.
        self._owner_kind_allowed = owner_kind_allowed or (lambda _owner, _kind: False)

    # ------------------------------------------------------------------
    # create
    # ------------------------------------------------------------------

    def create_skill(
        self,
        *,
        owner_scope: OwnerScope,
        tenant_id: str,
        name: str,
        caller: SkillCaller | None = None,
        permissions: set[str] | None = None,
        owner_id: str | None = None,
        team_id: str | None = None,
    ) -> FabricSkill:
        caller = _caller(caller, permissions)
        if owner_scope is OwnerScope.TEAM:
            if not team_id:
                raise SkillValidationError("teamId is required for a team skill", field="teamId")
        elif team_id is not None:
            raise SkillValidationError("teamId is forbidden for a non-team skill", field="teamId")
        owner = {
            OwnerScope.PLATFORM: "platform",
            OwnerScope.TENANT: tenant_id,
            OwnerScope.TEAM: team_id or "",
            OwnerScope.USER: caller.user_id or owner_id or "",
        }[owner_scope]
        if owner_scope is OwnerScope.USER and not owner:
            raise SkillOwnerCheckFailed("a user skill needs a signed-in owner")
        try:
            skill_md.check_name(name)
        except skill_md.SkillMdError as exc:
            raise SkillValidationError(str(exc), field=exc.field) from exc
        skill = FabricSkill(
            skill_id=new_prefixed_id("skill"),
            owner_scope=owner_scope,
            owner_id=owner,
            tenant_id=tenant_id,
            team_id=team_id if owner_scope is OwnerScope.TEAM else None,
            name=name,
            status=FabricSkillStatus.DRAFT,
            seeded=False,
            requested_tool_ids=[],
        )
        self._require(skill, caller, SKILLS_CREATE, switch=True)
        if any(
            s.name == name
            and s.owner_scope is owner_scope
            and s.owner_id == owner
            and s.status is not FabricSkillStatus.RETIRED
            for s in self._repo.list_skills()
        ):
            raise SkillNameTaken(f"this owner already has a skill named {name}")
        self._repo.put_skill(skill)
        return skill

    def import_skill(
        self,
        *,
        owner_scope: OwnerScope,
        tenant_id: str,
        skill_md: str,
        references: list[dict[str, Any]] | None = None,
        caller: SkillCaller | None = None,
        team_id: str | None = None,
    ) -> tuple[FabricSkill, FabricSkillVersion]:
        """Create a skill from a SKILL.md, publish it as version 1 and make it the default."""
        parsed = _parse(skill_md)
        skill = self.create_skill(
            owner_scope=owner_scope,
            tenant_id=tenant_id,
            name=parsed.name,
            caller=caller,
            team_id=team_id,
        )
        version = self.publish_version(
            skill.skill_id,
            {"skill_md": skill_md, "references": references or []},
            published_by=(caller.user_id if caller else ""),
            caller=caller,
        )
        return self.set_default_version(skill.skill_id, version.version, caller=caller), version

    def export_version(self, skill_id: str, version: str) -> dict[str, Any]:
        """A version as a SKILL.md and its reference files."""
        skill = self._get(skill_id)
        v = self._repo.get_version(skill_id, version)
        if v is None:
            raise NotFoundError(f"unknown version {version} of skill {skill_id}")
        text = skill_md.render(
            skill_md.ParsedSkill(
                name=skill.name,
                description=v.description,
                instructions=v.instructions,
                allowed_tools=list(v.requested_tool_ids),
                license=v.license,
                compatibility=v.compatibility,
                metadata=dict(v.metadata),
            )
        )
        return {"fileName": "SKILL.md", "skillMd": text, "references": list(v.references)}

    # ------------------------------------------------------------------
    # publish a version — immutable, behaviour only
    # ------------------------------------------------------------------

    def publish_version(
        self,
        skill_id: str,
        body: dict[str, Any],
        *,
        published_by: str,  # noqa: ARG002 — recorded by the audit layer
        permissions: set[str] | None = None,
        caller: SkillCaller | None = None,
    ) -> FabricSkillVersion:
        skill = self._get(skill_id)
        self._require_edit(skill, _caller(caller, permissions))
        if skill.status is FabricSkillStatus.RETIRED:
            raise SkillValidationError("a retired skill takes no new versions")

        # Behaviour only, never executable code.
        for key in _CODE_KEYS:
            if key in body:
                raise SkillValidationError(
                    f"a skill version carries behaviour only, not {key}", field=key
                )
        if body.get("skill_md") is not None:
            parsed = _parse(str(body["skill_md"]))
            if parsed.name != skill.name:
                raise SkillValidationError(
                    f"the SKILL.md is named {parsed.name}, not {skill.name}", field="name"
                )
            fields: dict[str, Any] = {
                "description": parsed.description,
                "instructions": parsed.instructions,
                "requested_tool_ids": list(parsed.allowed_tools),
                "license": parsed.license,
                "compatibility": parsed.compatibility,
                "metadata": dict(parsed.metadata),
            }
        else:
            fields = {
                "description": body.get("description"),
                "instructions": body.get("instructions"),
                "requested_tool_ids": list(body.get("requested_tool_ids") or []),
                "license": body.get("license"),
                "compatibility": body.get("compatibility"),
                "metadata": dict(body.get("metadata") or {}),
            }
        try:
            skill_md.check_fields(
                description=fields["description"],
                instructions=fields["instructions"],
                license=fields["license"],
                compatibility=fields["compatibility"],
                metadata=fields["metadata"],
            )
            references = skill_md.check_references(body.get("references"))
        except skill_md.SkillMdError as exc:
            raise SkillValidationError(str(exc), field=exc.field) from exc
        for tool_id in fields["requested_tool_ids"]:
            if not self._repo.tool_known(tool_id):
                raise SkillValidationError(
                    f"unknown requested tool id {tool_id}", field="requestedToolIds"
                )

        next_version = str(len(self._repo.list_versions(skill_id)) + 1)
        content = {**fields, "references": references}
        version = FabricSkillVersion(
            skill_id=skill_id,
            version=next_version,
            digest=_digest(content),
            description=str(fields["description"]).strip(),
            instructions=str(fields["instructions"]).strip(),
            references=references,
            requested_tool_ids=fields["requested_tool_ids"],
            license=fields["license"],
            compatibility=fields["compatibility"],
            metadata=fields["metadata"],
        )
        self._repo.put_version(version)
        return version

    # ------------------------------------------------------------------
    # default version — rewrites requestedToolIds
    # ------------------------------------------------------------------

    def set_default_version(
        self,
        skill_id: str,
        version: str,
        *,
        permissions: set[str] | None = None,
        caller: SkillCaller | None = None,
    ) -> FabricSkill:
        skill = self._get(skill_id)
        self._require_edit(skill, _caller(caller, permissions))
        v = self._repo.get_version(skill_id, version)
        if v is None:
            raise SkillValidationError(f"version {version} is not a published version")
        updated = skill.model_copy(
            update={
                "default_version": version,
                "status": FabricSkillStatus.ACTIVE,
                "requested_tool_ids": list(v.requested_tool_ids),
                "description": v.description,
            }
        )
        self._repo.put_skill(updated)
        return updated

    # ------------------------------------------------------------------
    # retire — switch-off never refuses it
    # ------------------------------------------------------------------

    def retire_skill(
        self,
        skill_id: str,
        *,
        permissions: set[str] | None = None,
        caller: SkillCaller | None = None,
    ) -> FabricSkill:
        skill = self._get(skill_id)
        # Retire needs skills:delete (or the platform equivalent) and the owner
        # check. A tenant switch that is off never refuses
        # it, so no switch is consulted here.
        self._require(skill, _caller(caller, permissions), SKILLS_DELETE, switch=False, retire=True)
        retired = skill.model_copy(update={"status": FabricSkillStatus.RETIRED})
        self._repo.put_skill(retired)
        return retired

    # ------------------------------------------------------------------
    # owner checks
    # ------------------------------------------------------------------

    def _require_edit(self, skill: FabricSkill, caller: SkillCaller) -> None:
        # skills:create also edits, as it did in phase 1.
        permission = SKILLS_EDIT if SKILLS_EDIT in caller.permissions else SKILLS_CREATE
        self._require(skill, caller, permission, switch=True)

    def _require(
        self,
        skill: FabricSkill,
        caller: SkillCaller,
        permission: str,
        *,
        switch: bool,
        retire: bool = False,
    ) -> None:
        """The owner checks for one create, edit or retire: the permission, the
        tenant's owner-kind switch and the team admin."""
        scope = skill.owner_scope
        if scope is OwnerScope.PLATFORM:
            if PLATFORM_AGENTS_MANAGE not in caller.permissions:
                raise SkillOwnerCheckFailed("platform skill needs platform.agents:manage")
            return
        if permission not in caller.permissions:
            raise SkillOwnerCheckFailed(f"{scope.value} skill needs {permission}")
        if scope is OwnerScope.TENANT:
            return
        if switch and not self._owner_kind_allowed(scope.value, "skills"):
            raise SkillOwnerCheckFailed(f"the tenant does not allow {scope.value}-owned skills")
        if scope is OwnerScope.TEAM:
            if AGENTS_MANAGE in caller.permissions:
                return
            # Asked only now; a failed lookup raises and never allows.
            if not self._team_admin(skill.team_id or "", caller.user_id):
                raise SkillOwnerCheckFailed("a team skill needs agents:manage or that team's admin")
            return
        # A user skill: its owner, and for a retire also a tenant admin.
        if skill.owner_id == caller.user_id and caller.user_id:
            return
        if retire and AGENTS_MANAGE in caller.permissions:
            return
        raise SkillOwnerCheckFailed("a personal skill is changed only by its owner")

    # ------------------------------------------------------------------
    # internal
    # ------------------------------------------------------------------

    def _get(self, skill_id: str) -> FabricSkill:
        skill = self._repo.get_skill(skill_id)
        if skill is None:
            raise NotFoundError(f"unknown skill {skill_id}")
        return skill


def _digest(body: dict[str, Any]) -> str:
    """A content digest over the version body."""
    serialised = json.dumps(body, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(serialised.encode("utf-8")).hexdigest()


def _parse(text: str) -> skill_md.ParsedSkill:
    try:
        return skill_md.parse(text)
    except skill_md.SkillMdError as exc:
        raise SkillValidationError(str(exc), field=exc.field) from exc


def _caller(caller: SkillCaller | None, permissions: set[str] | None) -> SkillCaller:
    """The callers of phase 1 passed ``permissions`` only; both forms work."""
    if caller is not None:
        return caller
    return SkillCaller(permissions=set(permissions or ()))
