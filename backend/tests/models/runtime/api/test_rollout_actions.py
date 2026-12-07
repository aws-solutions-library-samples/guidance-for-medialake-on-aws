"""``POST …/rollouts/{rolloutId}/abort`` and ``…/retry``."""

from __future__ import annotations

from models.runtime.state.enums import RolloutStatus

from . import flows as f
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN


def _installed(invoke, runtime_api) -> tuple[str, str]:  # noqa: ANN001
    data = f.install(invoke, preview_id=f.create_preview(invoke)["previewId"])["body"]["data"]
    return data["installationId"], data["rolloutId"]


def _act(invoke, iid, rid, action, key="act-1", permissions=PLATFORM_ADMIN):  # noqa: ANN001, ANN202
    path = f"/models/runtime/{iid}/rollouts/{rid}/{action}"
    return invoke("POST", path, permissions=permissions, key=key)


def test_abort_hands_the_running_rollout_to_the_worker(invoke, runtime_api, worker, builds) -> None:  # noqa: ANN001
    iid, rid = _installed(invoke, runtime_api)
    resp = _act(invoke, iid, rid, "abort")
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"] == {"installationId": iid, "rolloutId": rid, "action": "abort"}
    sent = worker.commands[-1]
    assert sent["action"] == "abort_rollout" and sent["rolloutId"] == rid
    assert sent["actor"]  # the worker's audit names the administrator
    # An exact replay hands it off again and returns the same result.
    again = _act(invoke, iid, rid, "abort")
    assert again["body"]["data"] == resp["body"]["data"]
    assert worker.commands[-1]["action"] == "abort_rollout"


def test_abort_of_a_closed_rollout_and_retry_of_a_running_one_are_409(
    invoke,
    runtime_api,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid, rid = _installed(invoke, runtime_api)
    retry = _act(invoke, iid, rid, "retry", key="r-1")
    assert (retry["statusCode"], retry["body"]["error"]["code"]) == (409, "STATE_CONFLICT")
    f.close_rollouts(runtime_api, iid)
    abort = _act(invoke, iid, rid, "abort", key="a-2")
    assert (abort["statusCode"], abort["body"]["error"]["code"]) == (409, "STATE_CONFLICT")
    missing = _act(invoke, iid, "01JC0000000000000000000000", "abort", key="a-3")
    assert missing["statusCode"] == 404


def test_retry_needs_rollback_failed(invoke, runtime_api, worker, builds) -> None:  # noqa: ANN001
    iid, rid = _installed(invoke, runtime_api)
    f.close_rollouts(runtime_api, iid, to=RolloutStatus.ROLLBACK_FAILED)
    resp = _act(invoke, iid, rid, "retry")
    assert resp["statusCode"] == 202, resp
    assert worker.commands[-1]["action"] == "retry_rollback"


def test_rollout_actions_need_manage(invoke, runtime_api, worker, builds) -> None:  # noqa: ANN001
    iid, rid = _installed(invoke, runtime_api)
    resp = _act(invoke, iid, rid, "abort", permissions=TENANT_ADMIN)
    assert resp["statusCode"] == 403
