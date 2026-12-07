"""Unit tests for PresetRepository with moto-mocked DynamoDB.

Covers:
- Key family: PRESET#{nodeId}#{presetId} on SYSTEM#NODES /
  TENANT#{tenantId}#NODES; #VERSION#{semver} children (system/platform only)
- Origin-driven mutability: tenant revision counter (optimistic lock);
  system/platform write-once #VERSION# records
- Tenant isolation: cross-tenant reads unrepresentable
- Both access patterns are clean partition queries (per-node + library)

"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.presets import NodePreset, NodePresetVersion, PresetOrigin

TABLE_NAME = "test-nodes-table"
TENANT_A = "tenant-aaaa"
TENANT_B = "tenant-bbbb"

_INTERNAL_KEYS = {"PK", "SK", "GSI1PK", "GSI1SK", "entityType", "entity_type"}


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _make_repo():
    import nodes.infra.preset_repository as repo_mod

    repo_mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return repo_mod.PresetRepository(table_name=TABLE_NAME)


def _tenant_preset(preset_id="my-preset", node_id="mediaconvert-submit", **overrides):
    defaults = {
        "preset_id": preset_id,
        "node_id": node_id,
        "node_version_range": "^2.0.0",
        "target_node_version": "2.0.0",
        "name": "My Preset",
        "origin": PresetOrigin.TENANT,
        "configuration": {"quality": 7},
    }
    defaults.update(overrides)
    return NodePreset(**defaults)


def _system_pair(preset_id="web-proxy", node_id="mediaconvert-submit", version="1.0.0"):
    pointer = NodePreset(
        preset_id=preset_id,
        node_id=node_id,
        node_version_range="^2.0.0",
        target_node_version="2.0.0",
        name="Web Proxy",
        origin=PresetOrigin.SYSTEM,
        configuration={"codec": "H264"},
    )
    record = NodePresetVersion(
        preset_id=preset_id,
        node_id=node_id,
        node_version_range="^2.0.0",
        target_node_version="2.0.0",
        version=version,
        origin=PresetOrigin.SYSTEM,
        configuration={"codec": "H264"},
    )
    return pointer, record


# ---------------------------------------------------------------------------
# Key family
# ---------------------------------------------------------------------------


@mock_aws
class TestKeyFamily:
    def test_tenant_preset_lands_on_tenant_partition(self):
        table = _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)

        item = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_A}#NODES",
                "SK": "PRESET#mediaconvert-submit#my-preset",
            }
        ).get("Item")
        assert item is not None
        assert item["entity_type"] == "NodePreset"
        assert item["origin"] == "tenant"
        assert item["revision"] == 0
        # No GSI keys — presets are partition-query-only (AR-P2-2)
        assert "GSI1PK" not in item

    def test_system_version_record_sk(self):
        table = _create_table()
        repo = _make_repo()
        pointer, record = _system_pair()
        repo.publish_version(pointer, record)

        item = table.get_item(
            Key={
                "PK": "SYSTEM#NODES",
                "SK": "PRESET#mediaconvert-submit#web-proxy#VERSION#1.0.0",
            }
        ).get("Item")
        assert item is not None
        assert item["entity_type"] == "NodePresetVersion"
        pointer_item = table.get_item(
            Key={"PK": "SYSTEM#NODES", "SK": "PRESET#mediaconvert-submit#web-proxy"}
        ).get("Item")
        assert pointer_item is not None
        assert pointer_item["latest_version"] == "1.0.0"

    def test_domain_models_carry_no_internal_keys(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        got = repo.get_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)
        assert got is not None
        dumped = got.model_dump()
        assert not (_INTERNAL_KEYS & set(dumped))


# ---------------------------------------------------------------------------
# Origin-driven mutability
# ---------------------------------------------------------------------------


@mock_aws
class TestTenantMutability:
    def test_update_bumps_revision_and_overwrites(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)

        updated = repo.update_tenant_preset(
            "mediaconvert-submit",
            "my-preset",
            {"configuration": {"quality": 9}, "name": "Renamed"},
            tenant_id=TENANT_A,
        )
        assert updated is not None
        assert updated.revision == 1
        assert updated.configuration == {"quality": 9}
        assert updated.name == "Renamed"

        again = repo.update_tenant_preset(
            "mediaconvert-submit",
            "my-preset",
            {"description": "d2"},
            tenant_id=TENANT_A,
        )
        assert again.revision == 2

    def test_optimistic_lock_conflict(self):
        from nodes.infra.preset_repository import PresetConflictError

        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.update_tenant_preset(
            "mediaconvert-submit", "my-preset", {"name": "x"}, tenant_id=TENANT_A
        )  # revision now 1

        with pytest.raises(PresetConflictError):
            repo.update_tenant_preset(
                "mediaconvert-submit",
                "my-preset",
                {"name": "stale"},
                tenant_id=TENANT_A,
                expected_revision=0,  # stale
            )

    def test_expected_revision_match_succeeds(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        updated = repo.update_tenant_preset(
            "mediaconvert-submit",
            "my-preset",
            {"name": "fresh"},
            tenant_id=TENANT_A,
            expected_revision=0,
        )
        assert updated.revision == 1

    def test_update_missing_returns_none(self):
        _create_table()
        repo = _make_repo()
        assert (
            repo.update_tenant_preset(
                "mediaconvert-submit", "ghost", {"name": "x"}, tenant_id=TENANT_A
            )
            is None
        )

    def test_duplicate_create_conflicts(self):
        from nodes.infra.preset_repository import PresetConflictError

        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        with pytest.raises(PresetConflictError):
            repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)

    def test_delete_tenant_preset(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        assert repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)
        assert repo.get_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A) is None
        # Second delete → False (idempotent signal)
        assert not repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)


# ---------------------------------------------------------------------------
# Soft delete — the record survives, and is invisible to every read that
# could offer it for use. This is the R2 mitigation: the filter lives in the
# repository so no read path can forget it.
# ---------------------------------------------------------------------------


@mock_aws
class TestSoftDelete:
    def test_delete_tombstones_rather_than_removing_the_row(self):
        """The item must still be there — it is what provenance points at."""
        table = _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)

        raw = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_A}#NODES",
                "SK": "PRESET#mediaconvert-submit#my-preset",
            }
        ).get("Item")
        assert raw is not None, "hard delete would destroy every instance's provenance target"
        assert raw["deleted"] is True
        assert raw["deleted_at"]

    def test_a_tombstone_is_invisible_to_every_read_path(self):
        """One assertion per read method, deliberately.

        A per-route tombstone filter is how one path eventually forgets and serves a
        deleted preset into the builder's picker, so the guarantee is pinned against
        each method rather than against the route that happens to call it.
        """
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.create_tenant_preset(_tenant_preset(preset_id="kept"), tenant_id=TENANT_A)
        repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)

        assert repo.get_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A) is None

        per_node = repo.list_presets_for_node("mediaconvert-submit", tenant_id=TENANT_A)
        assert [p.preset_id for p in per_node] == ["kept"]

        # Deprecated-inclusive listing must NOT also become delete-inclusive: they
        # are different questions ("hidden from browse" vs "gone").
        per_node_all = repo.list_presets_for_node(
            "mediaconvert-submit", tenant_id=TENANT_A, include_deprecated=True
        )
        assert [p.preset_id for p in per_node_all] == ["kept"]

        library, _ = repo.list_library(tenant_id=TENANT_A, include_deprecated=True)
        assert [p.preset_id for p in library] == ["kept"]

    def test_an_explicit_read_can_still_resolve_a_tombstone(self):
        """The whole point of soft delete: provenance can still name the preset."""
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)

        found = repo.get_preset(
            "mediaconvert-submit", "my-preset", tenant_id=TENANT_A, include_deleted=True
        )
        assert found is not None
        assert found.deleted is True
        assert found.name == "My Preset"

    def test_a_tombstoned_preset_cannot_be_updated(self):
        """Update must read as absent, not as a revision conflict — a caller cannot
        resolve a tombstone by refetching and retrying, which is what 409 invites."""
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)

        result = repo.update_tenant_preset(
            "mediaconvert-submit",
            "my-preset",
            {"name": "Resurrected"},
            tenant_id=TENANT_A,
        )
        assert result is None

    def test_restore_clears_the_tombstone(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        repo.delete_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)

        assert repo.restore_tenant_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)
        live = repo.get_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_A)
        assert live is not None
        assert live.deleted is False
        assert live.deleted_at is None

    def test_restoring_a_live_preset_is_a_no_op_signal(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)
        assert not repo.restore_tenant_preset(
            "mediaconvert-submit", "my-preset", tenant_id=TENANT_A
        )


@mock_aws
class TestImmutableVersions:
    def test_second_put_on_same_version_fails(self):
        from nodes.infra.preset_repository import PresetConflictError

        _create_table()
        repo = _make_repo()
        pointer, record = _system_pair()
        repo.publish_version(pointer, record)

        with pytest.raises(PresetConflictError):
            repo.publish_version(pointer, record)

    def test_new_version_moves_pointer(self):
        _create_table()
        repo = _make_repo()
        pointer, record = _system_pair()
        repo.publish_version(pointer, record)

        pointer2, record2 = _system_pair(version="1.1.0")
        pointer2.configuration = {"codec": "H265"}
        record2.configuration = {"codec": "H265"}
        repo.publish_version(pointer2, record2)

        got = repo.get_preset("mediaconvert-submit", "web-proxy")
        assert got.latest_version == "1.1.0"
        versions = repo.list_versions("mediaconvert-submit", "web-proxy")
        assert [v.version for v in versions] == ["1.1.0", "1.0.0"]
        # v1.0.0 body unchanged
        v1 = repo.get_version("mediaconvert-submit", "web-proxy", "1.0.0")
        assert v1.configuration == {"codec": "H264"}

    def test_the_pointer_only_ever_moves_FORWARDS(self):
        """Publishing an older version must not regress the latest pointer.

        The pointer write used to be an unconditional put, so its value followed
        write ORDER rather than version order. The seeder hits this whenever its
        manifest glob visits an older node version last — a preset's advertised
        latest silently went backwards.
        """
        _create_table()
        repo = _make_repo()

        pointer_new, record_new = _system_pair(version="1.2.0")
        repo.publish_version(pointer_new, record_new)

        pointer_old, record_old = _system_pair(version="1.1.0")
        repo.publish_version(pointer_old, record_old)

        got = repo.get_preset("mediaconvert-submit", "web-proxy")
        assert got.latest_version == "1.2.0", "an older publish regressed the pointer"
        # The older version record is still written — immutable history is complete.
        assert repo.get_version("mediaconvert-submit", "web-proxy", "1.1.0") is not None
        assert [v.version for v in repo.list_versions("mediaconvert-submit", "web-proxy")] == [
            "1.2.0",
            "1.1.0",
        ]

    def test_republishing_the_same_version_leaves_the_pointer_alone(self):
        """Equal is not newer. Guards the >= rather than > comparison."""
        from nodes.infra.preset_repository import PresetConflictError

        _create_table()
        repo = _make_repo()
        pointer, record = _system_pair(version="1.0.0")
        repo.publish_version(pointer, record)

        with pytest.raises(PresetConflictError):
            repo.publish_version(pointer, record)
        assert repo.get_preset("mediaconvert-submit", "web-proxy").latest_version == "1.0.0"


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


@mock_aws
class TestTenantIsolation:
    def test_cross_tenant_read_unrepresentable(self):
        _create_table()
        repo = _make_repo()
        repo.create_tenant_preset(_tenant_preset(), tenant_id=TENANT_A)

        # Tenant B resolves only its own partition → nothing
        assert repo.get_preset("mediaconvert-submit", "my-preset", tenant_id=TENANT_B) is None
        assert repo.list_presets_for_node("mediaconvert-submit", tenant_id=TENANT_B) == []
        library, _ = repo.list_library(tenant_id=TENANT_B)
        assert library == []

    def test_tenant_partition_requires_tenant_id(self):
        from nodes.infra.preset_repository import tenant_partition

        with pytest.raises(ValueError):
            tenant_partition("")


# ---------------------------------------------------------------------------
# Access patterns (partition queries)
# ---------------------------------------------------------------------------


@mock_aws
class TestAccessPatterns:
    def _seed_mixed(self, repo):
        # System preset for node A
        pointer, record = _system_pair(preset_id="sys-a", node_id="node-a")
        repo.publish_version(pointer, record)
        # Platform preset for node A
        p2, r2 = _system_pair(preset_id="plat-a", node_id="node-a")
        p2.origin = PresetOrigin.PLATFORM
        r2.origin = PresetOrigin.PLATFORM
        repo.publish_version(p2, r2)
        # Tenant presets for node A and node B
        repo.create_tenant_preset(
            _tenant_preset(preset_id="ten-a", node_id="node-a"), tenant_id=TENANT_A
        )
        repo.create_tenant_preset(
            _tenant_preset(preset_id="ten-b", node_id="node-b"), tenant_id=TENANT_A
        )

    def test_per_node_merges_origins(self):
        _create_table()
        repo = _make_repo()
        self._seed_mixed(repo)

        presets = repo.list_presets_for_node("node-a", tenant_id=TENANT_A)
        ids = {p.preset_id for p in presets}
        assert ids == {"sys-a", "plat-a", "ten-a"}
        origins = {p.origin for p in presets}
        assert origins == {
            PresetOrigin.SYSTEM,
            PresetOrigin.PLATFORM,
            PresetOrigin.TENANT,
        }
        # Version child records never leak into the pointer listing
        assert all(isinstance(p, NodePreset) for p in presets)

    def test_library_is_single_tenant_partition(self):
        _create_table()
        repo = _make_repo()
        self._seed_mixed(repo)

        library, last_key = repo.list_library(tenant_id=TENANT_A)
        ids = {p.preset_id for p in library}
        # Only the caller's tenant presets — cross-node
        assert ids == {"ten-a", "ten-b"}

    def test_platform_library(self):
        _create_table()
        repo = _make_repo()
        self._seed_mixed(repo)

        library, _ = repo.list_library(tenant_id="")
        ids = {p.preset_id for p in library}
        assert ids == {"sys-a", "plat-a"}

    def test_deprecated_excluded_by_default(self):
        _create_table()
        repo = _make_repo()
        self._seed_mixed(repo)
        repo.set_deprecated("node-a", "sys-a", True)

        default = repo.list_presets_for_node("node-a", tenant_id=TENANT_A)
        assert "sys-a" not in {p.preset_id for p in default}

        opted_in = repo.list_presets_for_node("node-a", tenant_id=TENANT_A, include_deprecated=True)
        assert "sys-a" in {p.preset_id for p in opted_in}


# ---------------------------------------------------------------------------
# Dated sunset
# ---------------------------------------------------------------------------


@mock_aws
class TestDatedSunset:
    """``set_sunset`` announces a date, and cancelling leaves NO residue.

    The residue is the point. If a cancelled announcement stored ``sunset_at=""``
    instead of removing the attribute, every reader would have to distinguish "empty
    string means no sunset" from "missing means no sunset" — two spellings of one
    state, and the badge only has to get it wrong once to tell a user their preset is
    being withdrawn when it is not.

    Also pins that a sunset is INDEPENDENT of ``deprecated``: announcing one must not
    withdraw the preset, because the whole value of a dated sunset is the window in
    which the preset is still usable and people can migrate off it.
    """

    def _seeded_pointer(self, repo):
        pointer, record = _system_pair()
        repo.publish_version(pointer, record)
        return pointer

    def test_announcing_a_sunset_stores_the_date_and_the_note(self):
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)

        updated = repo.set_sunset(
            "mediaconvert-submit",
            "web-proxy",
            sunset_at="2026-12-01",
            sunset_note="Superseded by web-proxy-1080p",
        )

        assert updated is not None
        assert updated.sunset_at == "2026-12-01"
        assert updated.sunset_note == "Superseded by web-proxy-1080p"
        # An announcement is not a withdrawal.
        assert updated.deprecated is False

    def test_a_note_is_optional(self):
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)

        updated = repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at="2026-12-01")

        assert updated is not None
        assert updated.sunset_at == "2026-12-01"
        assert updated.sunset_note == ""

    def test_cancelling_removes_both_attributes_rather_than_blanking_them(self):
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)
        repo.set_sunset(
            "mediaconvert-submit", "web-proxy", sunset_at="2026-12-01", sunset_note="why"
        )

        cancelled = repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at="")

        assert cancelled is not None
        assert cancelled.sunset_at is None
        assert cancelled.sunset_note == ""
        # Assert on the RAW item, not the model: the model would report `None` for a
        # stored empty string too, so only the item shows the attribute is gone.
        import boto3

        item = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE_NAME)
            .get_item(
                Key={"PK": "SYSTEM#NODES", "SK": "PRESET#mediaconvert-submit#web-proxy"},
            )["Item"]
        )
        assert "sunset_at" not in item
        assert "sunset_note" not in item

    def test_cancelling_a_preset_that_never_had_one_is_a_no_op(self):
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)

        cancelled = repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at=None)

        assert cancelled is not None
        assert cancelled.sunset_at is None

    def test_a_vanished_pointer_returns_none(self):
        _create_table()
        repo = _make_repo()

        assert repo.set_sunset("node-x", "gone", sunset_at="2026-12-01") is None

    def test_the_sunset_survives_a_deprecation_and_vice_versa(self):
        """The two writes touch disjoint attributes.

        They are separate `update_item` calls on the same row, so a PATCH that sets
        both has to leave both set — an accidental full-item write on either side
        would silently undo the other.
        """
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)

        repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at="2026-12-01", sunset_note="n")
        after = repo.set_deprecated("mediaconvert-submit", "web-proxy", True)

        assert after is not None
        assert after.sunset_at == "2026-12-01"
        assert after.sunset_note == "n"
        assert after.deprecated is True

        still = repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at="2027-01-01")
        assert still is not None
        assert still.deprecated is True
        assert still.sunset_at == "2027-01-01"

    def test_a_sunset_does_not_hide_the_preset_from_a_picker(self):
        """Announcing is not withdrawing — the list must still offer it.

        This is the behavioural half of "decoupled from `deprecated`". If a sunset
        filtered the preset out of `list_presets_for_node`, the announcement would
        take effect the moment it was made and nobody could migrate off a preset they
        can no longer see.
        """
        _create_table()
        repo = _make_repo()
        self._seeded_pointer(repo)
        repo.set_sunset("mediaconvert-submit", "web-proxy", sunset_at="2026-12-01")

        listed = repo.list_presets_for_node("mediaconvert-submit", tenant_id=TENANT_A)

        assert "web-proxy" in {p.preset_id for p in listed}
