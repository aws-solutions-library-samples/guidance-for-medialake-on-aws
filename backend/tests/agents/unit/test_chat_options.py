"""Chat options for models and the saved default model (tests first).

Exercises ``SessionService``'s model-choice surface: the chat options' model
list, the user's saved default model per agent,
and a model change that applies from the next turn.

Only the models part of chat options is in scope here. Server/tool availability
(the rest of) is resolved by the effective-tools service, injected as the
model catalogue's sibling; this step owns the model list and the saved default.

Pure domain service: the model catalogue, the preference repository, the
session repository and the clock are injected as protocols. No AWS imports.

"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import sessions as s  # noqa: E402

# -----------------------------------------------------------------------------
# Test doubles
# -----------------------------------------------------------------------------


class FixedClock:
    def __init__(self, start: str = "2026-10-25T00:00:00Z") -> None:
        self._now = start

    def now(self) -> str:
        return self._now

    def set(self, value: str) -> None:
        self._now = value


@dataclass
class FakeSessionRepository:
    sessions: dict[str, m.FabricSession] = field(default_factory=dict)

    def get(self, tenant_id: str, session_id: str) -> m.FabricSession | None:
        found = self.sessions.get(session_id)
        if found is None or found.tenant_id != tenant_id:
            return None
        return found

    def put(self, session: m.FabricSession) -> None:
        self.sessions[session.session_id] = session

    def delete(self, tenant_id: str, session_id: str) -> None:
        self.sessions.pop(session_id, None)


@dataclass
class FakePreferenceRepository:
    prefs: dict[tuple[str, str, str], m.UserAgentPreference] = field(default_factory=dict)

    def get(self, tenant_id: str, user_id: str, agent_id: str) -> m.UserAgentPreference | None:
        return self.prefs.get((tenant_id, user_id, agent_id))

    def put(self, pref: m.UserAgentPreference) -> None:
        self.prefs[(pref.tenant_id, pref.user_id, pref.agent_id)] = pref

    def delete(self, tenant_id: str, user_id: str, agent_id: str) -> None:
        self.prefs.pop((tenant_id, user_id, agent_id), None)

    def list_for_user(self, tenant_id: str, user_id: str) -> list[m.UserAgentPreference]:
        rows = [
            p
            for (t, u, _a), p in self.prefs.items()
            if t == tenant_id and u == user_id and p.default_model_profile_id is not None
        ]
        return sorted(rows, key=lambda p: p.updated_at, reverse=True)


@dataclass
class FakeModelCatalogue:
    """The models allowed by the tenant, supported by the agent and active."""

    allowed: dict[str, list[m.ModelProfile]] = field(default_factory=dict)
    agent_default: dict[str, str] = field(default_factory=dict)

    def allowed_for_agent(self, tenant_id: str, agent_id: str) -> list[m.ModelProfile]:
        return list(self.allowed.get(agent_id, []))

    def default_for_agent(self, tenant_id: str, agent_id: str) -> str:
        return self.agent_default.get(agent_id, "")

    def is_allowed(self, tenant_id: str, agent_id: str, model_profile_id: str) -> bool:
        return any(p.model_profile_id == model_profile_id for p in self.allowed.get(agent_id, []))


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def sessions_repo() -> FakeSessionRepository:
    return FakeSessionRepository()


@pytest.fixture
def prefs_repo() -> FakePreferenceRepository:
    return FakePreferenceRepository()


@pytest.fixture
def catalogue() -> FakeModelCatalogue:
    cat = FakeModelCatalogue()
    cat.allowed["a-1"] = [
        m.ModelProfile(
            model_profile_id="mp-1",
            display_name="Fast",
            provider_model_id="prov/fast",
            modalities=["text"],
        ),
        m.ModelProfile(
            model_profile_id="mp-2",
            display_name="Deep",
            provider_model_id="prov/deep",
            modalities=["text", "image"],
        ),
    ]
    cat.agent_default["a-1"] = "mp-1"
    return cat


@pytest.fixture
def service(sessions_repo, prefs_repo, catalogue, clock) -> s.SessionService:
    return s.SessionService(
        sessions=sessions_repo,
        preferences=prefs_repo,
        catalogue=catalogue,
        clock=clock,
    )


def _seed_session(repo, *, session_id="s-1", tenant_id="t-1", user_id="u-1", agent_id="a-1"):
    session = m.FabricSession(
        session_id=session_id,
        tenant_id=tenant_id,
        user_id=user_id,
        agent_id=agent_id,
        title="Chat",
        created_at="2026-10-25T00:00:00Z",
        updated_at="2026-10-25T00:00:00Z",
    )
    repo.put(session)
    return session


# -----------------------------------------------------------------------------
# Chat options list the allowed models with defaults
# -----------------------------------------------------------------------------


def test_model_options_BR6_8(service, sessions_repo, prefs_repo):
    """The options list the models allowed by the tenant, supported
    by the agent's default version and active, with the agent's default model
    and the user's saved default. A non-owner read is a 404."""
    _seed_session(sessions_repo)
    prefs_repo.put(
        m.UserAgentPreference(
            tenant_id="t-1",
            user_id="u-1",
            agent_id="a-1",
            default_model_profile_id="mp-2",
            updated_at="2026-10-25T00:00:00Z",
        )
    )

    options = service.get_model_options(tenant_id="t-1", user_id="u-1", session_id="s-1")

    assert [mdl["modelProfileId"] for mdl in options.models] == ["mp-1", "mp-2"]
    assert options.models[0]["displayName"] == "Fast"
    assert options.models[1]["modalities"] == ["text", "image"]
    # The agent's default model.
    assert options.default_model_profile_id == "mp-1"
    # The user's saved default for this agent.
    assert options.user_default_model_profile_id == "mp-2"

    # Non-owner: 404.
    with pytest.raises(s.SessionNotFound):
        service.get_model_options(tenant_id="t-1", user_id="u-2", session_id="s-1")


def test_model_options_user_default_null_when_none(service, sessions_repo):
    """userDefaultModelProfileId is null when the user saved no default."""
    _seed_session(sessions_repo)
    options = service.get_model_options(tenant_id="t-1", user_id="u-1", session_id="s-1")
    assert options.user_default_model_profile_id is None


# -----------------------------------------------------------------------------
# The user's saved default model per agent
# -----------------------------------------------------------------------------


def test_saved_default_model_per_agent_BR6_9_GD5(service, sessions_repo, prefs_repo, clock):
    """A model change with saveAsDefault records the user's
    default for that agent; listing and clearing act only on the caller's rows,
    and the list carries the newest first with a default only."""
    _seed_session(sessions_repo, session_id="s-1", agent_id="a-1")
    _seed_session(sessions_repo, session_id="s-2", agent_id="a-2")

    clock.set("2026-10-25T01:00:00Z")
    service.choose_model(
        tenant_id="t-1",
        user_id="u-1",
        session_id="s-1",
        model_profile_id="mp-2",
        save_as_default=True,
    )
    pref = prefs_repo.get("t-1", "u-1", "a-1")
    assert pref is not None
    assert pref.default_model_profile_id == "mp-2"
    assert pref.updated_at == "2026-10-25T01:00:00Z"

    # Another user's rows are untouched by this caller's list.
    prefs_repo.put(
        m.UserAgentPreference(
            tenant_id="t-1",
            user_id="u-9",
            agent_id="a-1",
            default_model_profile_id="mp-1",
            updated_at="2026-10-25T02:00:00Z",
        )
    )
    listed = service.list_model_defaults(tenant_id="t-1", user_id="u-1")
    assert [p.agent_id for p in listed] == ["a-1"]
    assert all(p.user_id == "u-1" for p in listed)

    # Clearing acts only on the caller's own row; applies from next run.
    service.clear_model_default(tenant_id="t-1", user_id="u-1", agent_id="a-1")
    assert prefs_repo.get("t-1", "u-1", "a-1") is None
    assert prefs_repo.get("t-1", "u-9", "a-1") is not None


def test_choose_model_refused_when_not_allowed(service, sessions_repo):
    """Options are a convenience; a model change still enforces, refusing
    a model the tenant does not allow with MODEL_NOT_ALLOWED and saving nothing."""
    _seed_session(sessions_repo)
    with pytest.raises(s.FabricError) as excinfo:
        service.choose_model(
            tenant_id="t-1",
            user_id="u-1",
            session_id="s-1",
            model_profile_id="mp-nope",
            save_as_default=True,
        )
    assert excinfo.value.code == m.FabricErrorCode.MODEL_NOT_ALLOWED


# -----------------------------------------------------------------------------
# A model change applies from the next turn
# -----------------------------------------------------------------------------


def test_model_change_applies_next_turn_FR3_4(service, sessions_repo, clock):
    """Changing the chat's model sets the session's selected model, which
    the next run reads; a run already started keeps its model. The change is
    recorded on the session, not applied retroactively to history."""
    session = _seed_session(sessions_repo)
    assert session.selected_model_profile_id is None

    clock.set("2026-10-25T03:00:00Z")
    updated = service.choose_model(
        tenant_id="t-1",
        user_id="u-1",
        session_id="s-1",
        model_profile_id="mp-2",
        save_as_default=False,
    )
    assert updated.selected_model_profile_id == "mp-2"
    assert updated.updated_at == "2026-10-25T03:00:00Z"

    # The persisted session carries the new choice for the next turn to read.
    stored = sessions_repo.get("t-1", "s-1")
    assert stored.selected_model_profile_id == "mp-2"
