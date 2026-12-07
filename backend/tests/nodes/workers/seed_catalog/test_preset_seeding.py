"""Unit tests for system preset seeding.

Covers: valid seed, invalid-config rejection (fail closed, naming the
file), idempotent re-run, and version bump — plus the seed→read path
(seeded presets appear via the repository read used by the API).

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.workers.seed_catalog.preset_seeding import (
    PresetSeedError,
    find_preset_files,
    seed_presets_for_node,
)

TABLE_NAME = "test-nodes-table"
NODE_ID = "mediaconvert-submit"
NODE_VERSION = "2.0.0"

CONFIG_SCHEMA = {
    "type": "object",
    "required": ["codec"],
    "properties": {
        "codec": {"type": "string", "enum": ["H264", "H265"]},
        "quality": {"type": "integer", "minimum": 1, "maximum": 10},
    },
    "additionalProperties": False,
}

VALID_PRESET = {
    "preset_id": "web-proxy-720p",
    "name": "Web Proxy 720p",
    "description": "H.264 proxy",
    "tags": ["proxy"],
    "version": "1.0.0",
    "configuration": {"codec": "H264", "quality": 7},
}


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


def _write_tree(tmp_path: Path, presets: list[dict]) -> Path:
    """Write a node dir with a manifest + presets/, returning the manifest path."""
    node_dir = tmp_path / NODE_ID / NODE_VERSION
    presets_dir = node_dir / "presets"
    presets_dir.mkdir(parents=True)
    manifest_path = node_dir / "node-manifest.json"
    (node_dir / "release.json").write_text(
        json.dumps(
            {
                "api_version": "medialake.release/v1",
                "released_at": "2026-09-06",
                "change_kind": "feature",
                "notes": "test",
            }
        )
    )  # R2: every version dir carries a release record
    manifest_path.write_text("{}", encoding="utf-8")
    for p in presets:
        (presets_dir / f"{p['preset_id']}.json").write_text(json.dumps(p), encoding="utf-8")
    return manifest_path


class TestDiscovery:
    def test_no_presets_dir(self, tmp_path):
        node_dir = tmp_path / NODE_ID / NODE_VERSION
        node_dir.mkdir(parents=True)
        manifest = node_dir / "node-manifest.json"
        (node_dir / "release.json").write_text(
            json.dumps(
                {
                    "api_version": "medialake.release/v1",
                    "released_at": "2026-09-06",
                    "change_kind": "feature",
                    "notes": "test",
                }
            )
        )  # R2: every version dir carries a release record
        manifest.write_text("{}", encoding="utf-8")
        assert find_preset_files(manifest) == []

    def test_finds_sorted_json(self, tmp_path):
        manifest = _write_tree(
            tmp_path,
            [
                dict(VALID_PRESET, preset_id="b-preset"),
                dict(VALID_PRESET, preset_id="a-preset"),
            ],
        )
        names = [f.name for f in find_preset_files(manifest)]
        assert names == ["a-preset.json", "b-preset.json"]


@mock_aws
class TestValidSeed:
    def test_seeds_pointer_and_version(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])

        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert counts == {
            "seeded": 1,
            "unchanged": 0,
            "metadata_refreshed": 0,
            # The ids exist so the caller can emit one domain event per preset it
            # actually changed — a count cannot name a preset.
            "seeded_ids": ["web-proxy-720p"],
            "refreshed_ids": [],
        }

        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer is not None
        assert pointer.origin.value == "system"
        assert pointer.latest_version == "1.0.0"
        assert pointer.target_node_version == NODE_VERSION
        assert pointer.node_version_range == f"^{NODE_VERSION}"

        record = repo.get_version(NODE_ID, "web-proxy-720p", "1.0.0")
        assert record is not None
        assert record.configuration == {"codec": "H264", "quality": 7}

    def test_seed_to_read_path(self, tmp_path):
        """Seeded presets appear via the read used by the API."""
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        listed = repo.list_presets_for_node(NODE_ID, tenant_id="tenant-x")
        assert [p.preset_id for p in listed] == ["web-proxy-720p"]

    def test_explicit_range_preserved(self, tmp_path):
        _create_table()
        repo = _make_repo()
        preset = dict(VALID_PRESET, node_version_range=">=2.0.0 <3.0.0")
        manifest = _write_tree(tmp_path, [preset])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.node_version_range == ">=2.0.0 <3.0.0"


@mock_aws
class TestInvalidRejection:
    def test_invalid_config_fails_loudly_naming_file(self, tmp_path):
        _create_table()
        repo = _make_repo()
        bad = dict(VALID_PRESET, configuration={"codec": "AV1"})  # not in enum
        manifest = _write_tree(tmp_path, [bad])

        with pytest.raises(PresetSeedError) as exc:
            seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert "web-proxy-720p.json" in str(exc.value)
        # Nothing persisted — fail closed
        assert repo.get_preset(NODE_ID, "web-proxy-720p") is None

    def test_malformed_json_fails(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [])
        (manifest.parent / "presets" / "broken.json").write_text("{not json", encoding="utf-8")

        with pytest.raises(PresetSeedError) as exc:
            seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert "broken.json" in str(exc.value)

    def test_partial_preset_skips_required(self, tmp_path):
        _create_table()
        repo = _make_repo()
        # No required "codec" — valid only because partial: true
        partial = dict(
            VALID_PRESET,
            preset_id="quality-only",
            partial=True,
            configuration={"quality": 9},
        )
        manifest = _write_tree(tmp_path, [partial])
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert counts["seeded"] == 1

    def test_partial_preset_still_validates_constraints(self, tmp_path):
        _create_table()
        repo = _make_repo()
        partial = dict(
            VALID_PRESET,
            preset_id="quality-bad",
            partial=True,
            configuration={"quality": 99},  # above maximum
        )
        manifest = _write_tree(tmp_path, [partial])
        with pytest.raises(PresetSeedError):
            seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)


@mock_aws
class TestIdempotency:
    def test_rerun_unchanged_is_noop(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])

        first = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        second = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert first == {
            "seeded": 1,
            "unchanged": 0,
            "metadata_refreshed": 0,
            "seeded_ids": ["web-proxy-720p"],
            "refreshed_ids": [],
        }
        assert second == {
            "seeded": 0,
            "unchanged": 1,
            "metadata_refreshed": 0,
            # Nothing changed, so nothing is announced — an unchanged re-seed
            # must not re-emit NodePresetCreated on every deploy.
            "seeded_ids": [],
            "refreshed_ids": [],
        }

    def test_changed_content_same_version_fails(self, tmp_path):
        """No #VERSION# record is ever overwritten — bump the SemVer."""
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        changed = dict(VALID_PRESET, configuration={"codec": "H265"})
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(changed), encoding="utf-8"
        )
        with pytest.raises(PresetSeedError):
            seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        # Original version body untouched
        record = repo.get_version(NODE_ID, "web-proxy-720p", "1.0.0")
        assert record.configuration == {"codec": "H264", "quality": 7}

    def test_version_bump_seeds_new_version(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        bumped = dict(VALID_PRESET, version="1.1.0", configuration={"codec": "H265"})
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(bumped), encoding="utf-8"
        )
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert counts["seeded"] == 1

        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.latest_version == "1.1.0"
        versions = repo.list_versions(NODE_ID, "web-proxy-720p")
        assert [v.version for v in versions] == ["1.1.0", "1.0.0"]


@mock_aws
class TestMetadataRefresh:
    """A metadata-only edit must reach the catalog without a version bump.

    The idempotency check compared ``configuration`` alone, so renaming a preset,
    retagging it, or widening its ``node_version_range`` reported ``unchanged`` and
    was silently dropped. The immutable body legitimately stays put — but the display
    metadata does not live in the version record, it lives on the pointer.
    """

    def _rewrite(self, manifest, **changes):
        updated = dict(VALID_PRESET, **changes)
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(updated), encoding="utf-8"
        )

    def test_a_rename_reaches_the_pointer(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        self._rewrite(manifest, name="Web Proxy 720p (H.264)")
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts == {
            "seeded": 0,
            "unchanged": 0,
            "metadata_refreshed": 1,
            "seeded_ids": [],
            "refreshed_ids": ["web-proxy-720p"],
        }
        assert repo.get_preset(NODE_ID, "web-proxy-720p").name == "Web Proxy 720p (H.264)"

    def test_tags_and_range_reach_the_pointer(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        self._rewrite(manifest, tags=["proxy", "web"], node_version_range=">=1.0.0 <3.0.0")
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.tags == ["proxy", "web"]
        assert pointer.node_version_range == ">=1.0.0 <3.0.0"

    def test_translations_reach_the_pointer_and_a_change_refreshes_it(self, tmp_path):
        """``presets.<id>.name|description`` in the version's locale files."""
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        fr = {"fr": {"presets.web-proxy-720p.name": "Proxy web 720p", "title": "Ignoré"}}
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo, fr)
        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.translations == {"fr": {"name": "Proxy web 720p"}}

        fr["fr"]["presets.web-proxy-720p.description"] = "Proxy H.264"
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo, fr)
        assert counts["refreshed_ids"] == ["web-proxy-720p"]
        assert repo.get_preset(NODE_ID, "web-proxy-720p").translations == {
            "fr": {"name": "Proxy web 720p", "description": "Proxy H.264"}
        }

    def test_a_refresh_never_moves_the_latest_pointer(self, tmp_path):
        """Metadata is not a release. Several node versions ship the same preset id,
        so a refresh running for an older one must not pull `latest_version` back."""
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        bumped = dict(VALID_PRESET, version="1.1.0", configuration={"codec": "H265"})
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(bumped), encoding="utf-8"
        )
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert repo.get_preset(NODE_ID, "web-proxy-720p").latest_version == "1.1.0"

        # Now re-seed the OLD file with only a metadata edit.
        self._rewrite(manifest, name="Renamed Old")
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.name == "Renamed Old"
        assert pointer.latest_version == "1.1.0", "a metadata refresh regressed the pointer"

    def test_an_untouched_catalog_writes_nothing(self, tmp_path):
        """Re-running an unchanged catalog must stay a pure read."""
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        before = repo.get_preset(NODE_ID, "web-proxy-720p").updated_at

        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts["metadata_refreshed"] == 0
        assert repo.get_preset(NODE_ID, "web-proxy-720p").updated_at == before

    def test_a_refresh_stamps_updated_at(self, tmp_path):
        """A refreshed pointer must carry a real ``updated_at``, not ``""``.

        The pointer is rebuilt from the manifest, where the field defaults to the
        empty string, and the write used to store it verbatim. The indexer turned
        that into ``null``, and the library read — which validates every hit back
        into a ``NodePreset`` — then failed the whole page. Seen live: one
        refreshed system preset made every shared-scope listing a 400.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        before = repo.get_preset(NODE_ID, "web-proxy-720p")

        self._rewrite(manifest, description="A clearer description")
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        after = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert after.updated_at, "refresh wrote an empty updated_at"
        assert after.updated_at >= before.updated_at
        assert after.created_at == before.created_at

    def test_a_refresh_backfills_an_empty_updated_at(self, tmp_path):
        """A pointer stored before the write stamped the field must self-heal.

        An empty ``updated_at`` reaches the search index as ``null``, which the library
        read cannot validate — one such row failed the WHOLE shared-scope page. The
        write is fixed, but rows already stored that way are only rewritten when
        something else about them changes, so a catalog whose manifests are all
        unchanged would keep serving the broken row forever.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        # Simulate the old write: blank the stored timestamp, nothing else.
        stored = repo.get_preset(NODE_ID, "web-proxy-720p")
        stored.updated_at = ""
        repo._table.put_item(  # noqa: SLF001 - reproducing a pre-fix row
            Item={
                "PK": "SYSTEM#NODES",
                "SK": f"PRESET#{NODE_ID}#web-proxy-720p",
                "entity_type": "NodePreset",
                **{**stored.model_dump(mode="json"), "updated_at": ""},
            }
        )
        assert repo.get_preset(NODE_ID, "web-proxy-720p").updated_at == ""

        # Re-run with an IDENTICAL manifest: nothing else changed.
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts["metadata_refreshed"] == 1
        assert repo.get_preset(NODE_ID, "web-proxy-720p").updated_at

    def test_a_refresh_preserves_governance_state(self, tmp_path):
        """A rename must not silently un-deprecate or un-sunset the preset.

        The refresh is a full `put_system_pointer` of a pointer rebuilt from the
        manifest, and the manifest has no concept of either flag — so every field not
        explicitly carried across was reset to its default. A platform admin who
        deprecated a shipped preset or announced its sunset would have had that undone
        by the next deploy that touched the preset's description, with no event and
        nothing in the log to say why the announcement disappeared.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        repo.set_deprecated(NODE_ID, "web-proxy-720p", True)
        repo.set_sunset(
            NODE_ID,
            "web-proxy-720p",
            sunset_at="2026-12-01",
            sunset_note="Superseded by web-proxy-1080p",
        )

        self._rewrite(manifest, description="A clearer description")
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts["metadata_refreshed"] == 1
        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.description == "A clearer description", "the refresh did not happen"
        assert pointer.deprecated is True
        assert pointer.sunset_at == "2026-12-01"
        assert pointer.sunset_note == "Superseded by web-proxy-1080p"

    def test_a_new_version_DOES_reset_governance_state(self, tmp_path):
        """The counterpart, and the reason the preservation is scoped to the refresh.

        An announcement is about the version that was current when it was made. A
        genuine publish supersedes that version, so carrying "going away on the 1st"
        forward onto the replacement would announce the sunset of a preset that was
        just renewed.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        repo.set_deprecated(NODE_ID, "web-proxy-720p", True)
        repo.set_sunset(NODE_ID, "web-proxy-720p", sunset_at="2026-12-01")

        bumped = dict(VALID_PRESET, version="2.0.0", configuration={"codec": "H265"})
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(bumped), encoding="utf-8"
        )
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        pointer = repo.get_preset(NODE_ID, "web-proxy-720p")
        assert pointer.latest_version == "2.0.0"
        assert pointer.deprecated is False
        assert pointer.sunset_at is None


@mock_aws
class TestManifestDeprecation:
    """A shipped preset can be retired from the tree, and only in that direction.

    `proxy-plus-frames` is the motivating case: it describes itself as parity with the
    default video pipeline, which stopped being true when that pipeline split its
    MediaConvert work into two jobs. Deleting the file would orphan every pipeline
    carrying it as provenance; leaving it offered would keep advertising a shape the
    pipeline moved away from. `deprecated: true` in the manifest is the middle path.
    """

    def test_a_new_preset_can_ship_deprecated(self, tmp_path):
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [dict(VALID_PRESET, deprecated=True)])
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts["seeded"] == 1
        assert repo.get_preset(NODE_ID, "web-proxy-720p").deprecated is True

    def test_flipping_the_manifest_retires_an_already_seeded_preset(self, tmp_path):
        """The realistic path: the preset was shipped live, a later deploy retires it.

        No version bump is involved (the body is unchanged), so this rides the
        metadata-refresh branch and must count as a change there.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert repo.get_preset(NODE_ID, "web-proxy-720p").deprecated is False

        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(dict(VALID_PRESET, deprecated=True)), encoding="utf-8"
        )
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)

        assert counts["metadata_refreshed"] == 1
        assert repo.get_preset(NODE_ID, "web-proxy-720p").deprecated is True

    def test_the_manifest_default_never_undeprecates(self, tmp_path):
        """`deprecated: false` (or absent) must not undo an admin's decision.

        Otherwise every deploy that touched the preset's description would silently
        re-offer something an operator retired — the exact failure the governance
        preservation in the refresh path exists to prevent.
        """
        _create_table()
        repo = _make_repo()
        manifest = _write_tree(tmp_path, [VALID_PRESET])
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        repo.set_deprecated(NODE_ID, "web-proxy-720p", True)

        # Absent flag + an unrelated metadata edit: refresh runs, deprecation stays.
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(dict(VALID_PRESET, description="Reworded")), encoding="utf-8"
        )
        seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert repo.get_preset(NODE_ID, "web-proxy-720p").deprecated is True

        # Explicit false, nothing else changed: a pure no-op, not a reactivation.
        (manifest.parent / "presets" / "web-proxy-720p.json").write_text(
            json.dumps(dict(VALID_PRESET, description="Reworded", deprecated=False)),
            encoding="utf-8",
        )
        counts = seed_presets_for_node(manifest, NODE_ID, NODE_VERSION, CONFIG_SCHEMA, repo)
        assert counts["unchanged"] == 1
        assert repo.get_preset(NODE_ID, "web-proxy-720p").deprecated is True
