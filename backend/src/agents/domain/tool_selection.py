"""A chat's server and tool selection.

A change names the configurationVersion it replaces (If-Match); a stale one is
409 SELECTION_CONFLICT with the current selection, and an id in both its
enabled and disabled lists is 400. A run pins the selection it started with:
a change applies to the next run of that chat only, and another chat of the
same user is untouched. Ids outside the user's effective set are kept but have
no effect.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from .errors import FabricError, FabricErrorCode, SharedErrorCode
from .models import SessionToolSelection

_LISTS = (
    ("enabledServerIds", "enabled_server_ids"),
    ("disabledServerIds", "disabled_server_ids"),
    ("enabledToolIds", "enabled_tool_ids"),
    ("disabledToolIds", "disabled_tool_ids"),
)
MAX_IDS = 500


class SelectionRace(Exception):
    """The repository's conditional write lost to another change."""


class SelectionRepository(Protocol):
    def get_selection(self, session_id: str) -> SessionToolSelection | None: ...
    def put_selection(self, selection: SessionToolSelection, *, expected_version: int) -> None: ...


def selection_view(selection: SessionToolSelection) -> dict[str, Any]:
    """ToolSelection."""
    return {
        "configurationVersion": selection.configuration_version,
        **{api: list(getattr(selection, attr)) for api, attr in _LISTS},
    }


class ToolSelectionService:
    def __init__(self, repo: SelectionRepository, *, clock: Callable[[], str]) -> None:
        self._repo = repo
        self._clock = clock

    def get(self, session: Any) -> SessionToolSelection:
        found = self._repo.get_selection(session.session_id)
        if found is not None:
            return found
        return SessionToolSelection(
            session_id=session.session_id,
            tenant_id=session.tenant_id,
            user_id=session.user_id,
            agent_id=session.agent_id,
            configuration_version=0,
            policy_version=0,
        )

    #: The run start's read: the selection the run pins.
    pin = get

    def put(
        self,
        session: Any,
        body: dict[str, Any],
        *,
        if_match: int,
        policy_version: int,
        limit_check: Callable[[SessionToolSelection], None] | None = None,
    ) -> SessionToolSelection:
        current = self.get(session)
        if if_match != current.configuration_version:
            raise self._conflict(current)
        values: dict[str, list[str]] = {}
        for api, attr in _LISTS:
            raw = body.get(api, [] if api.endswith("ToolIds") else None)
            if raw is None or not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
                raise FabricError(
                    SharedErrorCode.VALIDATION_ERROR,
                    f"{api} must be a list of ids",
                    details={"field": api},
                )
            if len(raw) > MAX_IDS:
                raise FabricError(
                    SharedErrorCode.VALIDATION_ERROR,
                    f"{api} holds at most {MAX_IDS} ids",
                    details={"field": api},
                )
            values[attr] = list(dict.fromkeys(raw))
        for kind, on, off in (
            ("server", "enabled_server_ids", "disabled_server_ids"),
            ("tool", "enabled_tool_ids", "disabled_tool_ids"),
        ):
            both = sorted(set(values[on]) & set(values[off]))
            if both:
                raise FabricError(
                    SharedErrorCode.VALIDATION_ERROR,
                    f"a {kind} id is in both the enabled and disabled lists",
                    details={"ids": both},
                )
        updated = current.model_copy(
            update={
                **values,
                "configuration_version": current.configuration_version + 1,
                "policy_version": policy_version,
                "updated_at": self._clock(),
            }
        )
        if limit_check is not None:
            # The effective set this selection would give, before it is stored.
            limit_check(updated)
        try:
            self._repo.put_selection(updated, expected_version=current.configuration_version)
        except SelectionRace:
            raise self._conflict(self.get(session)) from None
        return updated

    @staticmethod
    def _conflict(current: SessionToolSelection) -> FabricError:
        return FabricError(
            FabricErrorCode.SELECTION_CONFLICT,
            "the selection changed; reload it",
            details={"current": selection_view(current)},
        )
