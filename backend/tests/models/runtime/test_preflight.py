"""Hub preflights and the Hub import token record (task 5.2a, R8.5a).

Covers the cases the task names: expired result, changed input or catalog, failed vetting,
install replay, a preflight for another installation or source key, and the token record's
newest-check-wins rule. The state rules are tested pure; the table tests run on moto.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from models.runtime.errors import ErrorCode, PreflightError, StateError
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.enums import HubTokenStatus, PreflightStatus
from models.runtime.state.identity import hf_source_key, new_id
from models.runtime.state.preflight import (
    ADMIN_IMPORT_DIGEST,
    PREFLIGHT_RETENTION,
    PREFLIGHT_TTL,
    HubTokenRecord,
    Preflight,
    PreflightBinding,
    catalog_entry_digest,
    check_preflight_use,
)

from .state_builders import NOW

TABLE = "ml-dev-models-runtime"
REPO = "black-forest-labs/FLUX.1-schnell"
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"
KEY = "idem-1"


def binding(**over: Any) -> PreflightBinding:
    data: dict[str, Any] = {
        "operation": "install",
        "source_key": hf_source_key(REPO),
        "repo": REPO,
        "revision": SHA,
        "profile": "diffusers-async",
        "variant": "default",
        "catalog_digest": catalog_entry_digest({"repo": REPO, "revision": SHA}),
        "rules_version": "1",
    }
    data.update(over)
    return PreflightBinding.model_validate(data)


def preflight(status: PreflightStatus = PreflightStatus.PASSED, **over: Any) -> Preflight:
    created = over.pop("created_at", NOW)
    data: dict[str, Any] = {
        "preflight_id": new_id(at=created),
        "binding": binding(),
        "status": status,
        "run_id": "p" + "0" * 40,
        "token_used": True,
        "result": {"passed": status == PreflightStatus.PASSED, "files": []},
        "started_by": "admin",
        "created_at": created,
        "expires_at": created + PREFLIGHT_TTL,
        "ttl": int((created + PREFLIGHT_TTL + PREFLIGHT_RETENTION).timestamp()),
    }
    if status in (PreflightStatus.FAILED, PreflightStatus.REFUSED):
        data["error_code"] = "SECURITY_SCAN"
        data["message"] = "the Hub scan flagged vae/x"
    data.update(over)
    return Preflight.model_validate(data)


def use(
    p: Preflight | None,
    *,
    current: PreflightBinding | None = None,
    key: str = KEY,
    now=NOW,
    pid=None,
):
    return check_preflight_use(
        p,
        preflight_id=pid or (p.preflight_id if p else new_id(at=NOW)),
        current=current or binding(),
        idempotency_key=key,
        now=now,
    )


def _code(fn) -> ErrorCode:
    with pytest.raises(PreflightError) as exc:
        fn()
    return exc.value.code


# ── pure rules ────────────────────────────────────────────────────────────


def test_a_passing_unexpired_preflight_with_the_same_inputs_is_usable() -> None:
    assert not use(preflight()).replay


def test_an_expired_result_is_refused() -> None:
    p = preflight()
    assert _code(lambda: use(p, now=NOW + PREFLIGHT_TTL)) == ErrorCode.PREFLIGHT_EXPIRED
    # and once the table TTL deleted it, the ULID's age still says expired, not unknown
    old = new_id(at=NOW - timedelta(hours=2))
    assert _code(lambda: use(None, pid=old)) == ErrorCode.PREFLIGHT_EXPIRED
    assert _code(lambda: use(None, pid=new_id(at=NOW))) == ErrorCode.PREFLIGHT_NOT_FOUND


@pytest.mark.parametrize(
    "changed",
    [
        {"revision": "0" * 40},
        {"profile": "onnx-asr-lambda"},
        {"catalog_digest": catalog_entry_digest({"repo": REPO, "revision": SHA, "files": []})},
        {"rules_version": "2"},
    ],
    ids=["commit", "profile", "catalog", "rules"],
)
def test_a_changed_input_or_catalog_is_refused(changed) -> None:
    assert (
        _code(lambda: use(preflight(), current=binding(**changed))) == ErrorCode.PREFLIGHT_MISMATCH
    )


@pytest.mark.parametrize(
    "status", [PreflightStatus.REFUSED, PreflightStatus.FAILED, PreflightStatus.RUNNING]
)
def test_failed_vetting_or_an_unfinished_run_is_refused(status) -> None:
    with pytest.raises(PreflightError) as exc:
        use(preflight(status))
    assert exc.value.code == ErrorCode.PREFLIGHT_NOT_PASSED
    if status != PreflightStatus.RUNNING:
        assert "SECURITY_SCAN" in exc.value.message or "scan" in exc.value.message


def test_install_replay_and_a_second_use() -> None:
    consumed = preflight(PreflightStatus.CONSUMED, consumed_by=KEY, consumed_at=NOW)
    assert use(consumed).replay
    # still a replay after expiry: the install happened inside the hour
    assert use(consumed, now=NOW + timedelta(hours=3)).replay
    assert _code(lambda: use(consumed, key="other")) == ErrorCode.PREFLIGHT_CONSUMED


@pytest.mark.parametrize(
    "current",
    [
        {"source_key": hf_source_key("other/model")},
        {"source_key": hf_source_key(REPO, "fp8")},
        {"operation": "upgrade", "installation_id": new_id(at=NOW)},
    ],
    ids=["other-repo", "other-variant", "other-operation"],
)
def test_a_preflight_for_another_source_or_installation_is_refused(current) -> None:
    assert (
        _code(lambda: use(preflight(), current=binding(**current))) == ErrorCode.PREFLIGHT_MISMATCH
    )


def test_an_upgrade_preflight_is_bound_to_its_installation() -> None:
    iid = new_id(at=NOW)
    p = preflight(binding=binding(operation="upgrade", installation_id=iid))
    assert not use(p, current=binding(operation="upgrade", installation_id=iid)).replay
    other = binding(operation="upgrade", installation_id=new_id(at=NOW + timedelta(seconds=1)))
    assert _code(lambda: use(p, current=other)) == ErrorCode.PREFLIGHT_MISMATCH


def test_binding_shape_rules() -> None:
    with pytest.raises(ValueError, match="installation"):
        binding(operation="upgrade")
    with pytest.raises(ValueError, match="installation"):
        binding(installation_id=new_id(at=NOW))
    with pytest.raises(ValueError, match="admin import"):
        binding(admin_import=True)
    assert binding(admin_import=True, catalog_digest=ADMIN_IMPORT_DIGEST).admin_import


def test_the_catalog_digest_changes_with_any_entry_field() -> None:
    a = {"repo": REPO, "files": [{"file": "x", "sha256": "1"}]}
    b = {"repo": REPO, "files": [{"file": "x", "sha256": "2"}]}
    assert catalog_entry_digest(a) != catalog_entry_digest(b)
    assert catalog_entry_digest(a) == catalog_entry_digest(dict(reversed(list(a.items()))))


def test_item_invariants() -> None:
    with pytest.raises(ValueError, match="error_code"):
        preflight(PreflightStatus.REFUSED, error_code=None)
    with pytest.raises(ValueError, match="1h"):
        preflight(expires_at=NOW + timedelta(hours=2))
    with pytest.raises(ValueError, match="consuming key"):
        preflight(PreflightStatus.CONSUMED)
    with pytest.raises(ValueError, match="pending"):
        HubTokenRecord(status=HubTokenStatus.PENDING, updated_by="a", updated_at=NOW)


# ── table ─────────────────────────────────────────────────────────────────


@pytest.fixture()
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        client.update_time_to_live(
            TableName=TABLE, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        yield RuntimeTable(TABLE, client=client)


def test_a_preflight_is_stored_finished_once_and_consumed_once(table: RuntimeTable) -> None:
    p = preflight(PreflightStatus.RUNNING)
    table.put_preflight(p)
    from botocore.exceptions import ClientError  # noqa: PLC0415

    with pytest.raises(ClientError):  # a second put with the same ID never overwrites
        table.put_preflight(p)
    done = table.finish_preflight(
        p.preflight_id,
        run_id=p.run_id,
        status=PreflightStatus.PASSED,
        result={"passed": True},
        error_code=None,
        message=None,
        now=NOW,
    )
    assert done.status == PreflightStatus.PASSED and done.finished_at == NOW
    # a retried finalizer with the same outcome is a no-op; another outcome is a conflict
    table.finish_preflight(
        p.preflight_id,
        run_id=p.run_id,
        status=PreflightStatus.PASSED,
        result={"passed": True},
        error_code=None,
        message=None,
        now=NOW,
    )
    with pytest.raises(StateError):
        table.finish_preflight(
            p.preflight_id,
            run_id=p.run_id,
            status=PreflightStatus.FAILED,
            result={},
            error_code="BUILD_FAILED",
            message="x",
            now=NOW,
        )
    first = table.consume_preflight(p.preflight_id, current=binding(), idempotency_key=KEY, now=NOW)
    assert not first.replay and first.preflight.status == PreflightStatus.CONSUMED
    assert table.consume_preflight(
        p.preflight_id, current=binding(), idempotency_key=KEY, now=NOW
    ).replay
    with pytest.raises(PreflightError) as exc:
        table.consume_preflight(p.preflight_id, current=binding(), idempotency_key="k2", now=NOW)
    assert exc.value.code == ErrorCode.PREFLIGHT_CONSUMED


def test_a_finish_from_another_run_is_refused(table: RuntimeTable) -> None:
    p = preflight(PreflightStatus.RUNNING)
    table.put_preflight(p)
    with pytest.raises(StateError):
        table.finish_preflight(
            p.preflight_id,
            run_id="other",
            status=PreflightStatus.PASSED,
            result={},
            error_code=None,
            message=None,
            now=NOW,
        )


def test_an_expired_preflight_cannot_be_consumed_even_racing_the_check(table: RuntimeTable) -> None:
    p = preflight(PreflightStatus.PASSED)
    table.put_preflight(p)
    later = NOW + PREFLIGHT_TTL + timedelta(seconds=1)
    with pytest.raises(PreflightError) as exc:
        table.consume_preflight(p.preflight_id, current=binding(), idempotency_key=KEY, now=later)
    assert exc.value.code == ErrorCode.PREFLIGHT_EXPIRED
    # the transaction item itself carries the expiry condition
    item = table.consume_preflight_item(p.preflight_id, idempotency_key=KEY, now=later)
    assert "expires_at > :now" in item["Update"]["ConditionExpression"]


def test_the_newest_token_check_wins(table: RuntimeTable) -> None:
    assert table.get_hub_token() is None
    table.put_hub_token_pending(run_id="t1", actor="admin", now=NOW)
    table.put_hub_token_pending(run_id="t2", actor="admin", now=NOW)  # a newer value replaced it
    assert not table.finish_hub_token(
        run_id="t1", status=HubTokenStatus.VALID, reason=None, facts={}, now=NOW
    )
    assert table.get_hub_token().status == HubTokenStatus.PENDING
    assert table.finish_hub_token(
        run_id="t2",
        status=HubTokenStatus.INVALID,
        reason="has repo.write",
        facts={"fineGrained": True},
        now=NOW,
    )
    record = table.get_hub_token()
    assert record.status == HubTokenStatus.INVALID and record.reason == "has repo.write"
    assert record.facts == {"fineGrained": True}


def test_the_backend_rules_version_is_the_vetting_modules() -> None:
    """A preflight is bound to the rules version; the API and the build must agree on it."""
    import re  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from models.runtime.state.preflight import HUB_RULES_VERSION  # noqa: PLC0415

    src = (
        Path(__file__).resolve().parents[4] / "scripts" / "model_runtime" / "hub_vetting.py"
    ).read_text()
    (version,) = re.findall(r'^RULES_VERSION = "([^"]+)"', src, flags=re.M)
    assert version == HUB_RULES_VERSION
