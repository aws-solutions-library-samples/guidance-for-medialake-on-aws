"""RunService model resolution, refusal and clearing (tests first).

Covers (resolve the model; refuse any the tenant does not allow or the
agent does not support), (a refused model is cleared from the user's
stored choices), FS Q10 A / (the response is still 422 and the stored
choices naming the refused profile are cleared so the chat can resend).

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))
_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain.errors import FabricError, FabricErrorCode  # noqa: E402
from runs_fakes import build_service, chat_start_request  # noqa: E402


def test_resolves_model_BR7_2():
    """The requested model is request.modelProfileId, else the session's
    selected, else the user's saved default, else the version default."""
    svc, deps = build_service()

    # 1. Explicit request wins.
    deps.sessions.set_selected("s-1", "mp-2")
    deps.prefs.set_default("u-1", "a-1", "mp-2")
    res = svc.start_run(chat_start_request(model_profile_id="mp-1"))
    assert deps.runs.get(res.run_id).model_profile_id == "mp-1"

    # 2. No request -> the session's selected model.
    res = svc.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert deps.runs.get(res.run_id).model_profile_id == "mp-2"

    # 3. No request, no session choice -> the user's saved default.
    deps.sessions.set_selected("s-1", None)
    res = svc.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert deps.runs.get(res.run_id).model_profile_id == "mp-2"

    # 4. Nothing anywhere -> the version's default.
    deps.sessions.set_selected("s-1", None)
    deps.prefs.set_default("u-1", "a-1", None)
    res = svc.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert deps.runs.get(res.run_id).model_profile_id == "mp-1"


def test_refuses_disallowed_model_BR7_3():
    """A model not active, not allowed by the tenant, or not supported by the
    resolved version is refused with 422 MODEL_NOT_ALLOWED; no run is created,
    whatever the client sent."""
    svc, deps = build_service(tenant_allowed_models=["mp-1"])

    with pytest.raises(FabricError) as ei:
        svc.start_run(chat_start_request(model_profile_id="mp-2"))
    assert ei.value.code == FabricErrorCode.MODEL_NOT_ALLOWED
    assert ei.value.details.get("modelProfileId") == "mp-2"
    assert deps.runs.all() == []


def test_clears_refused_choice_FS_Q10A():
    """When the refused profile is the session's selected model it is cleared;
    when it is the user's saved default that is cleared too. The error is still
    MODEL_NOT_ALLOWED (Q10 A)."""
    svc, deps = build_service(tenant_allowed_models=["mp-1"])
    deps.sessions.set_selected("s-1", "mp-2")
    deps.prefs.set_default("u-1", "a-1", "mp-2")

    with pytest.raises(FabricError) as ei:
        svc.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert ei.value.code == FabricErrorCode.MODEL_NOT_ALLOWED

    # Both stored choices that named the refused profile are now cleared.
    assert deps.sessions.get("s-1").selected_model_profile_id is None
    assert deps.prefs.get_default("u-1", "a-1") is None


def test_does_not_clear_unrelated_choice_BR7_3():
    """A refusal does not clear a stored choice that names a *different*
    profile than the one refused (is scoped to the refused profile)."""
    svc, deps = build_service(tenant_allowed_models=["mp-1"])
    deps.sessions.set_selected("s-1", "mp-3")  # a different, unrelated choice
    deps.prefs.set_default("u-1", "a-1", "mp-3")

    with pytest.raises(FabricError):
        # explicit mp-2 is refused; the stored mp-3 is unrelated
        svc.start_run(chat_start_request(model_profile_id="mp-2", session_id="s-1"))

    assert deps.sessions.get("s-1").selected_model_profile_id == "mp-3"
    assert deps.prefs.get_default("u-1", "a-1") == "mp-3"
