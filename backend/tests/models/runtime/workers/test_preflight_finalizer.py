"""The trusted preflight finalizer (task 5.2a, R8.5a).

The build is not trusted to decide anything: these tests make it lie (another role, another
repo, files that differ from the reviewed catalog) and check the finalizer refuses.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from models.runtime.hub_catalog import entry_digest, import_entry
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.bundle import build_role_name, staging_result_key
from models.runtime.state.enums import HubTokenStatus, PreflightStatus
from models.runtime.state.identity import hf_source_key, new_id
from models.runtime.state.preflight import (
    ADMIN_IMPORT_DIGEST,
    PREFLIGHT_RETENTION,
    PREFLIGHT_TTL,
    Preflight,
    PreflightBinding,
)
from models.runtime.workers.preflight_finalizer.handler import PreflightFinalizer, PreflightSettings

from .. import state_builders as b

TABLE = "ml-dev-models-runtime"
REPO = "black-forest-labs/FLUX.1-schnell"
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"
SETTINGS = PreflightSettings(
    "ml", "dev", "aws", "123456789012", "bucket", "ml-dev-modelctl-staging"
)
RUN = "p" + "5" * 40
ROLE_NAME = build_role_name("ml", "dev", RUN)
ROLE_ARN = f"arn:aws:iam::123456789012:role/{ROLE_NAME}"


class Objects:
    def __init__(self) -> None:
        self.docs: dict[str, Any] = {}

    def get_json(self, key: str) -> Any:
        return self.docs.get(key)


class Builds:
    def __init__(self, **build: Any) -> None:
        self.build = {
            "buildStatus": "SUCCEEDED",
            "projectName": SETTINGS.staging_project_name,
            "serviceRole": ROLE_ARN,
        } | build

    def get(self, build_id: str) -> dict[str, Any] | None:
        return self.build if build_id else None


class Roles:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete(self, name: str) -> None:
        self.deleted.append(name)


@pytest.fixture()
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "t",
        "AWS_SECRET_ACCESS_KEY": "t",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        client.update_time_to_live(
            TableName=TABLE, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        yield RuntimeTable(TABLE, client=client)


def _entry():
    entry = import_entry(REPO)
    assert entry is not None
    return entry


def _running(table: RuntimeTable, *, admin: bool = False) -> Preflight:
    created = b.NOW
    entry = _entry()
    p = Preflight(
        preflight_id=new_id(at=created),
        binding=PreflightBinding(
            operation="install",
            source_key=hf_source_key(REPO),
            repo=REPO,
            revision=SHA,
            profile="diffusers-async",
            variant="default",
            catalog_digest=ADMIN_IMPORT_DIGEST if admin else entry_digest(entry),
            rules_version="1",
            admin_import=admin,
        ),
        status=PreflightStatus.RUNNING,
        run_id=RUN,
        token_used=True,
        started_by="admin",
        created_at=created,
        expires_at=created + PREFLIGHT_TTL,
        ttl=int((created + PREFLIGHT_TTL + PREFLIGHT_RETENTION).timestamp()),
    )
    table.put_preflight(p)
    return p


def _vet_result(**over: Any) -> dict[str, Any]:
    files = [f.model_dump(mode="json", exclude_none=True) for f in _entry().files]
    out = {
        "status": "succeeded",
        "mode": "vet-only",
        "runId": RUN,
        "repo": REPO,
        "revision": SHA,
        "profile": "diffusers-async",
        "rulesVersion": "1",
        "passed": True,
        "license": "Apache-2.0",
        "gated": True,
        "files": files,
        "refusals": [],
        "tokenUsed": True,
        "debug": {"headers": "never stored"},
    }
    out.update(over)
    return out


def _fin(table, objects=None, builds=None, roles=None) -> PreflightFinalizer:
    return PreflightFinalizer(
        table=table,
        objects=objects or Objects(),
        builds=builds or Builds(),
        roles=roles or Roles(),
        settings=SETTINGS,
        clock=lambda: b.NOW,
    )


def _with_result(result: dict[str, Any]) -> Objects:
    o = Objects()
    o.docs[staging_result_key(RUN)] = result
    return o


def test_a_passing_vet_is_recorded_redacted_and_the_role_deleted(table) -> None:
    p = _running(table)
    roles = Roles()
    out = _fin(table, _with_result(_vet_result()), roles=roles).vet(
        {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    )
    assert out["status"] == "passed"
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.PASSED and len(stored.result["files"]) == 23
    assert "debug" not in stored.result and "status" not in stored.result
    assert roles.deleted == [ROLE_NAME]


def test_a_refusal_is_recorded_with_its_rule_and_help(table) -> None:
    p = _running(table)
    refusal = {
        "code": "GATED_NO_TOKEN",
        "rule": "R9.5",
        "message": "gated",
        "help": {"modelUrl": "https://huggingface.co/x/y"},
    }
    _fin(table, _with_result(_vet_result(passed=False, refusals=[refusal], files=[]))).vet(
        {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    )
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.REFUSED and stored.error_code == "GATED_NO_TOKEN"
    assert stored.result["refusals"][0]["help"]["modelUrl"] == "https://huggingface.co/x/y"


@pytest.mark.parametrize(
    ("builds", "result", "code"),
    [
        (Builds(serviceRole="arn:aws:iam::123456789012:role/other"), _vet_result(), "BUILD_FAILED"),
        (Builds(projectName="another-project"), _vet_result(), "BUILD_FAILED"),
        (Builds(buildStatus="FAILED"), _vet_result(), "BUILD_FAILED"),
        (Builds(), _vet_result(repo="other/repo"), "BUILD_FAILED"),
        (Builds(), _vet_result(runId="someone-else"), "BUILD_FAILED"),
        (Builds(), _vet_result(mode="token-check"), "BUILD_FAILED"),
        (Builds(), None, "BUILD_FAILED"),
    ],
    ids=["role", "project", "status", "repo", "run", "mode", "no-result"],
)
def test_a_build_that_cannot_be_trusted_fails_the_preflight(table, builds, result, code) -> None:
    p = _running(table)
    objects = _with_result(result) if result else Objects()
    _fin(table, objects, builds).vet({"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"})
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.FAILED and stored.error_code == code


def test_files_that_differ_from_the_reviewed_entry_fail_the_preflight(table) -> None:
    p = _running(table)
    result = _vet_result()
    result["files"][0] = {**result["files"][0], "sha256": "0" * 64}
    _fin(table, _with_result(result)).vet(
        {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    )
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.FAILED and stored.error_code == "HASH_MISMATCH"


def _entry_with_companion():
    from models.runtime.hf_catalog import ImportModel  # noqa: PLC0415

    data = _entry().model_dump(mode="json", exclude_none=True)
    data["companions"] = [
        {
            "repo": "InstantX/FLUX.1-dev-Controlnet-Union",
            "revision": "4f32d6f2b220f8873d49bb8acc073e1df180c994",
            "mount": "controlnet",
            "license": data["license"],
            "files": [
                {
                    "file": "diffusion_pytorch_model.safetensors",
                    "sha256": "2" * 64,
                    "size": 6_603_953_920,
                    "lfs": True,
                }
            ],
        }
    ]
    return ImportModel.model_validate(data)


def _companion_result(**over: Any) -> dict[str, Any]:
    c = _entry_with_companion().companions[0]
    entry = {
        "repo": c.repo,
        "revision": c.revision,
        "mount": c.mount,
        "license": c.license,
        "weightBytes": 6_603_953_920,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in c.files],
        "extra": "dropped",
    }
    entry.update(over)
    return _vet_result(companions=[entry])


def _finalize_with_companion(table, result: dict[str, Any]):
    p = _running(table)
    fin = _fin(table, _with_result(result))
    fin.catalog = lambda repo, variant: _entry_with_companion()
    fin.vet({"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"})
    return table.get_preflight(p.preflight_id)


def test_a_vetted_companion_is_recorded_redacted(table) -> None:
    stored = _finalize_with_companion(table, _companion_result())
    assert stored.status == PreflightStatus.PASSED
    (c,) = stored.result["companions"]
    assert c["mount"] == "controlnet" and "extra" not in c
    assert c["files"][0]["file"] == "diffusion_pytorch_model.safetensors"


_OTHER_HASH = [
    {
        "file": "diffusion_pytorch_model.safetensors",
        "sha256": "0" * 64,
        "size": 6_603_953_920,
        "lfs": True,
    }
]


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (_vet_result(), "PREFLIGHT_MISMATCH"),
        (_companion_result(revision="f" * 40), "PREFLIGHT_MISMATCH"),
        (_companion_result(files=[]), "HASH_MISMATCH"),
        (_companion_result(files=_OTHER_HASH), "HASH_MISMATCH"),
    ],
    ids=["missing", "other-commit", "no-files", "other-hash"],
)
def test_a_companion_that_differs_from_the_reviewed_entry_fails(table, result, code) -> None:
    stored = _finalize_with_companion(table, result)
    assert stored.status == PreflightStatus.FAILED and stored.error_code == code


def test_a_companion_the_entry_does_not_review_fails_the_preflight(table) -> None:
    p = _running(table)
    _fin(table, _with_result(_companion_result())).vet(
        {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    )
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.FAILED and stored.error_code == "PREFLIGHT_MISMATCH"


def test_an_admin_import_is_not_compared_with_a_catalog_entry(table) -> None:
    p = _running(table, admin=True)
    result = _vet_result()
    result["files"] = result["files"][:5]  # whatever the profile selected
    _fin(table, _with_result(result)).vet(
        {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    )
    assert table.get_preflight(p.preflight_id).status == PreflightStatus.PASSED


def test_a_caught_failure_records_the_builds_typed_code(table) -> None:
    p = _running(table)
    objects = _with_result(
        {
            "status": "failed",
            "mode": "vet-only",
            "runId": RUN,
            "errorCode": "GATED_ACCESS_DENIED",
            "message": "steps…",
        }
    )
    _fin(table, objects).fail(
        {"preflightId": p.preflight_id, "runId": RUN, "error": {"Error": "States.TaskFailed"}}
    )
    stored = table.get_preflight(p.preflight_id)
    assert stored.status == PreflightStatus.FAILED and stored.error_code == "GATED_ACCESS_DENIED"


def test_a_retried_finalizer_is_a_no_op(table) -> None:
    p = _running(table)
    fin = _fin(table, _with_result(_vet_result()))
    event = {"preflightId": p.preflight_id, "runId": RUN, "buildId": "b1"}
    assert fin.vet(event)["status"] == "passed"
    assert fin.vet(event)["status"] == "passed"


def test_a_token_check_records_valid_or_invalid_for_the_current_run(table) -> None:
    table.put_hub_token_pending(run_id=RUN, actor="admin", now=b.NOW)
    result = {
        "status": "succeeded",
        "mode": "token-check",
        "runId": RUN,
        "valid": False,
        "reason": "has repo.write",
        "facts": {
            "account": "importer",
            "fineGrained": True,
            "canReadGatedRepos": True,
            "forbiddenPermissions": ["repo.write"],
            "extra": "dropped",
        },
    }
    out = _fin(table, _with_result(result)).token({"runId": RUN, "buildId": "b1"})
    assert out == {"status": "invalid", "current": True}
    record = table.get_hub_token()
    assert record.status == HubTokenStatus.INVALID and record.reason == "has repo.write"
    assert "extra" not in record.facts and record.facts["account"] == "importer"


def test_a_failed_token_check_marks_the_token_invalid(table) -> None:
    table.put_hub_token_pending(run_id=RUN, actor="admin", now=b.NOW)
    _fin(table).fail({"mode": "token-check", "runId": RUN, "error": {"Error": "States.Timeout"}})
    assert table.get_hub_token().status == HubTokenStatus.INVALID


def test_the_token_never_reaches_the_record(table) -> None:
    table.put_hub_token_pending(run_id=RUN, actor="admin", now=b.NOW)
    secret = "hf_" + "Z" * 34
    result = {
        "status": "succeeded",
        "mode": "token-check",
        "runId": RUN,
        "valid": True,
        "reason": None,
        "facts": {"account": "importer", "token": secret},
    }
    _fin(table, _with_result(result)).token({"runId": RUN, "buildId": "b1"})
    assert secret not in json.dumps(table.get_hub_token().model_dump(mode="json"))


def test_the_bundled_catalog_is_the_repository_catalog() -> None:
    from models.runtime.hf_catalog import CATALOG_RELATIVE_PATH  # noqa: PLC0415

    repo_root = Path(__file__).resolve().parents[5]
    assert (repo_root / CATALOG_RELATIVE_PATH).is_file() and _entry().revision == SHA
