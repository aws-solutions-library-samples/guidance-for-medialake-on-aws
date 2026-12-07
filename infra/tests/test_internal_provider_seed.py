"""The ``internal`` provider must be seeded, or the internal catalog branch never runs.

``catalog-sync/index.ts`` iterates providers that ALREADY EXIST and dispatches
the internal catalog on ``case 'internal'``. Nothing created an ``internal``
provider, so that branch was unreachable in a live deployment: the ONNX catalog could be
rendered perfectly into ``ONNX_MODEL_CATALOG`` and still register zero models, because the
loop that reads it never iterated. Verified in ml2-uat — the providers list held exactly
one row, ``PROVIDER#bedrock``.

The provider row is what this file tests; its models come from the runtime table
, synced when a runtime Deployment changes status.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_HANDLER = (
    Path(__file__).resolve().parent.parent
    / "custom_resources"
    / "seed_bedrock_provider"
    / "handler.py"
)


@pytest.fixture(scope="module")
def seed_handler() -> Any:
    """Load the custom-resource handler by path — it is Lambda asset code, not a package."""
    spec = importlib.util.spec_from_file_location("seed_provider_handler", _HANDLER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeConditionalCheckFailed(Exception):
    pass


class _FakeTable:
    """Records writes and emulates the conditional-put contract for idempotency."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        exceptions = type(
            "Exceptions", (), {"ConditionalCheckFailedException": _FakeConditionalCheckFailed}
        )
        client = type("Client", (), {"exceptions": exceptions()})
        self.meta = type("Meta", (), {"client": client()})()

    def get_item(self, Key: dict[str, str]) -> dict[str, Any]:  # noqa: N803
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": dict(item)} if item is not None else {}

    def put_item(
        self,
        Item: dict[str, Any],  # noqa: N803
        ConditionExpression: str = "",  # noqa: N803
        ExpressionAttributeValues: dict[str, Any] | None = None,  # noqa: N803
    ) -> None:
        """Emulate both conditional-put contracts this seeder uses.

        Two shapes, because the seeder has two kinds of row:

        * ``attribute_not_exists(PK)`` — put-if-absent, for the ``internal`` provider.
          It has no authored shape to re-land and ``catalog-sync`` writes modelCount /
          lastSyncedAt onto it, which a deploy-time refresh would stamp back over.
        * ``attribute_not_exists(PK) OR seededBy = :seeded_by`` — refresh-if-seed-owned,
          for bedrock and aws-transcribe, so a fix to their shape actually lands while an
          operator who took the row over through the API keeps it.

        The second form is what main added; the fake predated it and rejected the
        ``ExpressionAttributeValues`` kwarg outright.
        """
        key = (Item["PK"], Item["SK"])
        existing = self.items.get(key)
        if existing is not None and ConditionExpression:
            values = ExpressionAttributeValues or {}
            owner = values.get(":seeded_by")
            seed_owned = owner is not None and existing.get("seededBy") == owner
            if not seed_owned:
                raise _FakeConditionalCheckFailed(key)
        self.items[key] = Item


def _seeded_sks(table: _FakeTable) -> set[str]:
    return {sk for _, sk in table.items}


def test_the_internal_provider_is_seeded_when_requested(
    seed_handler: Any,
) -> None:
    table = _FakeTable()
    created = seed_handler._seed_internal_provider(table, "default")
    assert created is True
    assert "PROVIDER#internal" in _seeded_sks(table)


def test_the_seeded_provider_is_dispatchable_by_the_sync_loop(seed_handler: Any) -> None:
    """The loop filters on `status === 'active' && config.autoSyncModels`, then switches
    on `type`. All three have to be right or the row exists and is still skipped."""
    table = _FakeTable()
    seed_handler._seed_internal_provider(table, "default")
    item = table.items[("TENANT#default", "PROVIDER#internal")]
    assert item["type"] == "internal"
    assert item["status"] == "active"
    assert item["config"]["autoSyncModels"] is True
    assert item["providerId"] == "internal"
    assert item["tenantId"] == "default"


def test_no_credential_is_required(seed_handler: Any) -> None:
    """`case 'internal'` resolves no credential — the inference functions are invoked
    with the service's own role."""
    table = _FakeTable()
    seed_handler._seed_internal_provider(table, "default")
    item = table.items[("TENANT#default", "PROVIDER#internal")]
    assert item["credentialRef"] == ""


def test_health_uses_the_canonical_band_field(seed_handler: Any) -> None:
    table = _FakeTable()
    seed_handler._seed_internal_provider(table, "default")
    item = table.items[("TENANT#default", "PROVIDER#internal")]
    assert item["healthBand"] in {"healthy", "unknown", "degraded", "error"}


def test_both_seeded_providers_use_the_canonical_band_field(seed_handler: Any) -> None:
    """`Provider.healthBand` is what the read path exposes and `create-provider.ts`
    writes. The Bedrock row wrote `healthStatus`, so the one provider no human creates
    was the one reporting no health at all."""
    table = _FakeTable()
    seed_handler._seed_bedrock_provider(table, "default", "us-east-1")
    seed_handler._seed_internal_provider(table, "default")
    for sk in ("PROVIDER#bedrock", "PROVIDER#internal"):
        item = table.items[("TENANT#default", sk)]
        assert "healthStatus" not in item, f"{sk} writes a field nothing reads"
        assert item["healthBand"] in {"healthy", "unknown", "degraded", "error"}


def test_seeding_twice_is_idempotent(seed_handler: Any) -> None:
    table = _FakeTable()
    assert seed_handler._seed_internal_provider(table, "default") is True
    assert seed_handler._seed_internal_provider(table, "default") is False


def test_the_handler_skips_the_internal_provider_when_not_requested(
    seed_handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`onnx.enabled = false` must not leave an active provider that syncs nothing."""
    table = _FakeTable()
    monkeypatch.setattr(seed_handler.dynamodb, "Table", lambda _name: table)
    monkeypatch.setattr(seed_handler, "_trigger_catalog_sync", lambda _fn: None)

    seed_handler.handler(
        {
            "RequestType": "Create",
            "ResourceProperties": {"TableName": "t", "SeedInternalProvider": "false"},
        },
        None,
    )
    assert "PROVIDER#internal" not in _seeded_sks(table)
    assert "PROVIDER#bedrock" in _seeded_sks(table)


def test_the_handler_seeds_both_providers_when_requested(
    seed_handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _FakeTable()
    monkeypatch.setattr(seed_handler.dynamodb, "Table", lambda _name: table)
    synced: list[str] = []
    monkeypatch.setattr(seed_handler, "_trigger_catalog_sync", lambda fn: synced.append(fn))

    seed_handler.handler(
        {
            "RequestType": "Create",
            "ResourceProperties": {
                "TableName": "t",
                "SeedInternalProvider": "true",
                "CatalogSyncFunctionName": "sync-fn",
            },
        },
        None,
    )
    assert {"PROVIDER#bedrock", "PROVIDER#internal"} <= _seeded_sks(table)
    assert synced == ["sync-fn"]


def test_an_update_that_adds_the_internal_provider_triggers_a_sync(
    seed_handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turning ONNX on is an UPDATE on an existing deployment. Without a sync trigger the
    models stay unregistered until the nightly schedule, which reads as a broken deploy."""
    table = _FakeTable()
    monkeypatch.setattr(seed_handler.dynamodb, "Table", lambda _name: table)
    synced: list[str] = []
    monkeypatch.setattr(seed_handler, "_trigger_catalog_sync", lambda fn: synced.append(fn))

    # Bedrock already seeded by the original Create, so only `internal` is new.
    seed_handler._seed_bedrock_provider(table, "default", "us-east-1")
    seed_handler.handler(
        {
            "RequestType": "Update",
            "ResourceProperties": {
                "TableName": "t",
                "SeedInternalProvider": "true",
                "CatalogSyncFunctionName": "sync-fn",
            },
        },
        None,
    )
    assert "PROVIDER#internal" in _seeded_sks(table)
    assert synced == ["sync-fn"], "a newly seeded internal provider must trigger a sync"


def test_an_update_with_every_provider_present_does_not_sync(
    seed_handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runtime models reach the catalog on their Deployment's status change,
    so a deploy that creates no provider has nothing to sync."""
    table = _FakeTable()
    monkeypatch.setattr(seed_handler.dynamodb, "Table", lambda _name: table)
    synced: list[str] = []
    monkeypatch.setattr(seed_handler, "_trigger_catalog_sync", lambda fn: synced.append(fn))
    seed_handler._seed_bedrock_provider(table, "default", "us-east-1")
    seed_handler._seed_internal_provider(table, "default")
    seed_handler._seed_transcribe_provider(table, "default", "us-east-1", "2")
    seed_handler.handler(
        {
            "RequestType": "Update",
            "ResourceProperties": {
                "TableName": "t",
                "SeedInternalProvider": "true",
                "CatalogSyncFunctionName": "sync-fn",
                "SeedRevision": "2",
            },
        },
        None,
    )
    assert synced == []


def test_a_refresh_keeps_the_rate_catalog_sync_fetched() -> None:
    """The Transcribe row is refreshed on every deploy; catalog sync owns its rate.
    A full put that dropped it priced every job until the next nightly sync as unknown."""
    import custom_resources.seed_bedrock_provider.handler as h

    table = _FakeTable()
    item = {
        "PK": "TENANT#default",
        "SK": "PROVIDER_MODEL#aws-transcribe#batch",
        "seededBy": h.SEEDED_BY,
    }
    table.items[(item["PK"], item["SK"])] = {**item, "pricing": {"perAudioSecond": "0.0001"}}
    assert h._put_seed_owned(table, dict(item), "transcribe batch")
    assert table.items[(item["PK"], item["SK"])]["pricing"] == {"perAudioSecond": "0.0001"}
