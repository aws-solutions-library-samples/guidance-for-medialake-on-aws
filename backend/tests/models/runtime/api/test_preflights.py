"""Hub preflight and Hub import token routes."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest

from models.runtime.api import deps
from models.runtime.state.enums import HubTokenStatus, PreflightStatus
from models.runtime.state.identity import hf_source_key, new_id

from .conftest import PLATFORM_ADMIN, TENANT_ADMIN

REPO = "black-forest-labs/FLUX.1-schnell"
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"
TOKEN = "hf_" + "Q" * 34


@dataclass
class FakeWriter:
    values: list[str] = field(default_factory=list)

    def write(self, value: str) -> None:
        self.values.append(value)


@dataclass
class FakeStarter:
    started: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False

    def start(self, request) -> None:
        if self.fail:
            raise RuntimeError("states:StartExecution throttled")
        self.started.append(dict(request))


@pytest.fixture()
def hub(monkeypatch, runtime_api):
    ports = deps.HubPorts(preflights=FakeStarter(), token=FakeWriter(), admin_import=False)
    monkeypatch.setattr(deps, "hub", lambda: ports)
    return ports


def _set_admin_import(monkeypatch, hub, on: bool):
    ports = deps.HubPorts(preflights=hub.preflights, token=hub.token, admin_import=on)
    monkeypatch.setattr(deps, "hub", lambda: ports)
    return ports


def _start(invoke, body=None, perms=PLATFORM_ADMIN):
    body = body or {"operation": "install", "source": {"type": "huggingface", "repo": REPO}}
    return invoke("POST", "/models/runtime/preflights", permissions=perms, body=body)


def test_a_catalog_preflight_starts_vet_only_with_the_reviewed_commit(invoke, hub, audit) -> None:
    resp = _start(invoke)
    assert resp["statusCode"] == 202, resp
    data = resp["body"]["data"]
    assert (
        data["status"] == "running"
        and data["revision"] == SHA
        and data["profile"] == "diffusers-async"
    )
    assert data["trust"] == "catalog" and data["tokenUsed"] is False
    (started,) = hub.preflights.started
    assert started["mode"] == "vet-only" and started["repo"] == REPO and started["revision"] == SHA
    assert started["withToken"] is False and started["runId"] == f"pf-{data['preflightId']}"
    (event,) = audit.of("ModelHubPreflightStarted")
    assert (
        event["repo"] == REPO and event["commit"] == SHA and event["profile"] == "diffusers-async"
    )
    assert event["token_used"] is False and event["actor_id"]


def test_a_valid_token_is_used_and_any_other_state_is_not(invoke, hub, runtime_api, clock) -> None:
    runtime_api.put_hub_token_pending(run_id="tk-1", actor="a", now=clock())
    assert _start(invoke)["body"]["data"]["tokenUsed"] is False  # pending is not valid
    runtime_api.finish_hub_token(
        run_id="tk-1", status=HubTokenStatus.VALID, reason=None, facts={}, now=clock()
    )
    assert _start(invoke)["body"]["data"]["tokenUsed"] is True
    assert hub.preflights.started[-1]["withToken"] is True


def test_a_different_commit_or_profile_than_the_catalog_is_refused(invoke, hub) -> None:
    for extra in ({"revision": "0" * 40}, {"profile": "onnx-asr-lambda"}):
        body = {"operation": "install", "source": {"type": "huggingface", "repo": REPO, **extra}}
        resp = _start(invoke, body)
        assert (
            resp["statusCode"] == 409 and resp["body"]["error"]["code"] == "PREFLIGHT_MISMATCH"
        ), resp
    assert hub.preflights.started == []


def test_a_repository_outside_the_catalog_needs_admin_import(invoke, hub, monkeypatch) -> None:
    body = {
        "operation": "install",
        "source": {
            "type": "huggingface",
            "repo": "someone/model",
            "revision": "a" * 40,
            "profile": "diffusers-async",
        },
    }
    resp = _start(invoke, body)
    assert resp["statusCode"] == 403 and resp["body"]["error"]["code"] == "HUB_IMPORT_NOT_ALLOWED"
    _set_admin_import(monkeypatch, hub, True)
    resp = _start(invoke, body)
    assert resp["statusCode"] == 202 and resp["body"]["data"]["trust"] == "unreviewed"
    assert resp["body"]["data"]["adminImport"] is True
    missing = {"operation": "install", "source": {"type": "huggingface", "repo": "someone/model"}}
    assert _start(invoke, missing)["statusCode"] == 400


@pytest.mark.parametrize(
    "perms",
    [TENANT_ADMIN, "platform.models:read", ""],
    ids=["tenant-star-star", "read-only", "none"],
)
def test_starting_a_preflight_needs_platform_models_manage(invoke, hub, perms) -> None:
    assert _start(invoke, perms=perms)["statusCode"] == 403
    assert hub.preflights.started == []


def test_a_preflight_that_could_not_start_is_recorded_failed(invoke, hub, runtime_api) -> None:
    hub.preflights.fail = True
    resp = _start(invoke)
    assert resp["statusCode"] == 503
    # the stored item says so, rather than staying 'running' for an hour
    items = runtime_api.client.scan(TableName=runtime_api.table_name)["Items"]
    (p,) = [i for i in items if i["PK"]["S"].startswith("PREFLIGHT#")]
    assert p["status"]["S"] == PreflightStatus.FAILED.value


def test_get_shows_the_result_and_expiry(invoke, hub, runtime_api, clock) -> None:
    pid = _start(invoke)["body"]["data"]["preflightId"]
    stored = runtime_api.get_preflight(pid)
    runtime_api.finish_preflight(
        pid,
        run_id=stored.run_id,
        status=PreflightStatus.REFUSED,
        result={
            "passed": False,
            "refusals": [
                {
                    "code": "GATED_NO_TOKEN",
                    "rule": "R9.5",
                    "message": "gated",
                    "help": {"modelUrl": f"https://huggingface.co/{REPO}"},
                }
            ],
        },
        error_code="GATED_NO_TOKEN",
        message="gated",
        now=clock(),
    )
    data = invoke("GET", f"/models/runtime/preflights/{pid}", permissions="platform.models:read")[
        "body"
    ]["data"]
    assert data["status"] == "refused" and data["errorCode"] == "GATED_NO_TOKEN"
    assert data["result"]["refusals"][0]["help"]["modelUrl"].endswith(REPO)
    clock.advance(timedelta(hours=1))
    data = invoke("GET", f"/models/runtime/preflights/{pid}", permissions="platform.models:read")[
        "body"
    ]["data"]
    assert data["status"] == "expired"
    assert (
        invoke(
            "GET",
            f"/models/runtime/preflights/{new_id(at=clock())}",
            permissions="platform.models:read",
        )["statusCode"]
        == 404
    )
    assert (
        invoke("GET", f"/models/runtime/preflights/{pid}", permissions=TENANT_ADMIN)["statusCode"]
        == 403
    )


def test_an_upgrade_preflight_must_name_a_hub_installation_of_the_same_source(invoke, hub) -> None:
    body = {"operation": "upgrade", "source": {"type": "huggingface", "repo": REPO}}
    assert _start(invoke, body)["statusCode"] == 400  # no installationId
    body["installationId"] = new_id()
    assert _start(invoke, body)["statusCode"] == 404  # no such installation


# ── Hub import token ──────────────────────────────────────────────────────


def test_setting_the_token_writes_it_once_and_returns_only_its_state(
    invoke, hub, runtime_api, audit
) -> None:
    resp = invoke(
        "PUT", "/models/runtime/hub-token", permissions=PLATFORM_ADMIN, body={"token": TOKEN}
    )
    assert resp["statusCode"] == 202 and resp["body"]["data"]["status"] == "pending"
    assert hub.token.values == [TOKEN]
    (started,) = hub.preflights.started
    assert (
        started["mode"] == "token-check"
        and started["withToken"] is True
        and started["runId"].startswith("tk-")
    )
    # the value is nowhere but the secret
    assert TOKEN not in resp["raw"]
    assert TOKEN not in json.dumps(
        runtime_api.client.scan(TableName=runtime_api.table_name)["Items"]
    )
    assert TOKEN not in json.dumps(audit.events)
    assert TOKEN not in json.dumps(started)


def test_a_value_that_is_not_a_token_is_refused_unwritten(invoke, hub) -> None:
    for value in ("not-a-token", "hf_short", "Bearer " + TOKEN):
        resp = invoke(
            "PUT", "/models/runtime/hub-token", permissions=PLATFORM_ADMIN, body={"token": value}
        )
        assert resp["statusCode"] == 400, resp
        assert value not in resp["raw"]
    assert hub.token.values == []


def test_reading_the_token_state(invoke, hub, runtime_api, clock) -> None:
    assert (
        invoke("GET", "/models/runtime/hub-token", permissions="platform.models:read")["body"][
            "data"
        ]["status"]
        == "not_set"
    )
    runtime_api.put_hub_token_pending(run_id="tk-9", actor="a", now=clock())
    runtime_api.finish_hub_token(
        run_id="tk-9",
        status=HubTokenStatus.INVALID,
        reason="has repo.write",
        facts={
            "account": "importer",
            "canReadGatedRepos": True,
            "forbiddenPermissions": ["repo.write"],
        },
        now=clock(),
    )
    data = invoke("GET", "/models/runtime/hub-token", permissions="platform.models:read")["body"][
        "data"
    ]
    assert data == {
        "status": "invalid",
        "reason": "has repo.write",
        "account": "importer",
        "canReadGatedRepos": True,
        "forbiddenPermissions": ["repo.write"],
        "updatedAt": data["updatedAt"],
        "checkedAt": data["checkedAt"],
    }


@pytest.mark.parametrize(
    "perms", [TENANT_ADMIN, "platform.models:read"], ids=["tenant-star-star", "read-only"]
)
def test_setting_the_token_needs_platform_models_manage(invoke, hub, perms) -> None:
    assert (
        invoke("PUT", "/models/runtime/hub-token", permissions=perms, body={"token": TOKEN})[
            "statusCode"
        ]
        == 403
    )
    assert hub.token.values == []


def test_a_deployment_without_the_secret_refuses_to_set_it(invoke, hub, monkeypatch) -> None:
    monkeypatch.setattr(
        deps,
        "hub",
        lambda: deps.HubPorts(preflights=hub.preflights, token=None, admin_import=False),
    )
    resp = invoke(
        "PUT", "/models/runtime/hub-token", permissions=PLATFORM_ADMIN, body={"token": TOKEN}
    )
    assert resp["statusCode"] == 503 and resp["body"]["error"]["code"] == "HUB_TOKEN_UNAVAILABLE"


# ── a Hub installation's upgrade ──────────────────────────────────────────


def test_a_hub_upgrade_without_a_preflight_is_refused(invoke, hub, runtime_api, clock) -> None:
    from models.runtime.infra.runtime_table import _marshal, to_item  # noqa: PLC0415

    from .. import state_builders as b  # noqa: PLC0415

    key = hf_source_key(REPO)
    model = b.model(
        source_key=key,
        source_repo=REPO,
        canonical_model_id=REPO,
        provider_model_id=f"huggingface/{REPO}#default",
    )
    runtime_api.client.put_item(TableName=runtime_api.table_name, Item=_marshal(to_item(model)))
    body = {"previewId": new_id(at=clock()), "targetVersion": "1.0.1"}
    resp = invoke(
        "POST",
        f"/models/runtime/{model.installation_id}/upgrade",
        permissions=PLATFORM_ADMIN,
        body=body,
        key="k1",
    )
    assert resp["statusCode"] == 400 and resp["body"]["error"]["code"] == "PREFLIGHT_REQUIRED", resp
    body["preflightId"] = new_id(at=clock())
    resp = invoke(
        "POST",
        f"/models/runtime/{model.installation_id}/upgrade",
        permissions=PLATFORM_ADMIN,
        body=body,
        key="k2",
    )
    # with a preflight named, the preview is checked first: there is none
    assert resp["body"]["error"]["code"] == "PREVIEW_NOT_FOUND", resp


def test_a_token_check_sends_every_path_the_state_machine_reads(invoke, hub) -> None:
    """modelctl-preflight reads $.repo, $.revision… in both branches; a missing one fails it."""
    _start(invoke)
    invoke("PUT", "/models/runtime/hub-token", permissions=PLATFORM_ADMIN, body={"token": TOKEN})
    vet, token = hub.preflights.started
    assert set(vet) == set(token)
    assert token["repo"] == "" and token["preflightId"] == token["runId"].removeprefix("tk-")
