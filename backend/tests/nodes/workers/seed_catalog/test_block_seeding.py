"""System block seeding — the shipped blocks land, and a broken one fails the deploy.

Uses the REAL ``extensions/blocks/`` tree so that a block whose members drift
from the catalog is caught here as well as by G17, and a moto table so the
seed → read path is the same one the API uses.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.workers.seed_catalog.block_seeding import (  # noqa: E402
    find_block_manifests,
    seed_blocks,
)

REPO = Path(__file__).resolve().parents[5]
BLOCKS_DIR = REPO / "extensions" / "blocks"
NODES_DIR = REPO / "extensions" / "nodes"
TABLE = "test-nodes-table"


def _table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName=TABLE,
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


def _catalog_handles(node_type: str, version: str):
    """Handles straight off the shipped node manifest — what the seeder would
    have just upserted."""
    manifest = NODES_DIR / node_type / version / "node-manifest.json"
    if not manifest.is_file():
        return None
    conns = json.loads(manifest.read_text()).get("connections") or {}

    def shape(h):
        return {"name": h["name"], "kinds": h.get("kinds") or [], "label": h.get("label", "")}

    return [shape(h) for h in conns.get("inputs") or []], [
        shape(h) for h in conns.get("outputs") or []
    ]


def _make_repo():
    """Table + repository inside the active moto context.

    The repository module is imported HERE, not at module scope: its top-level
    ``boto3.resource("dynamodb")`` must run after moto is active, and the class
    must be taken off the module whose resource was rebound. Same as the preset
    seeding test."""
    _table()
    import nodes.infra.block_repository as mod

    mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return mod.BlockRepository(TABLE)


@mock_aws
class TestShippedBlocks:
    def test_there_are_shipped_blocks(self) -> None:
        assert len(find_block_manifests(BLOCKS_DIR)) >= 4

    def test_every_shipped_block_seeds_and_reads_back(self) -> None:
        repo = _make_repo()
        seeded, errors = seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        assert errors == [], "\n".join(errors)
        assert seeded == len(find_block_manifests(BLOCKS_DIR))

        listed = repo.list_blocks()
        assert {b.block_id for b in listed} >= {
            "async-align-words",
            "async-split-sentences",
            "speaker-diarization",
            "transcribe-to-metadata",
        }
        for b in listed:
            assert b.origin == "system"
            assert b.owner_tenant_id is None
            assert b.updated_at, "put_system_block must stamp updated_at"

    def test_every_shipped_block_carries_its_french_text(self) -> None:
        """The newest version's locales/fr.json reaches the row."""
        repo = _make_repo()
        seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        for b in repo.list_blocks():
            fr = b.translations["fr"]
            assert fr["name"] and fr["name"] != b.name, b.block_id
            assert "release.notes" not in fr
            for m in b.members:
                if m.label:
                    assert fr[f"members.{m.member_id}.label"], (b.block_id, m.member_id)
            for p in b.presets:
                assert fr[f"presets.{p.preset_id}.name"], (b.block_id, p.preset_id)

    def test_needs_and_gives_are_derived_from_the_catalog(self) -> None:
        repo = _make_repo()
        seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        align = repo.get_block("async-align-words")
        assert align is not None
        # The submitter's input is the block's Need; the collector's non-error
        # outputs are its Gives. Error paths never appear.
        assert [p.member_id for p in align.inputs] == ["m1"]
        assert all(p.member_id == "m3" for p in align.outputs)
        assert all("error" not in p.kinds for p in align.outputs)

    def test_a_re_run_is_idempotent(self) -> None:
        repo = _make_repo()
        seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        first = {b.block_id: b.name for b in repo.list_blocks()}
        seeded, errors = seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        assert errors == [] and seeded == len(first)
        assert {b.block_id: b.name for b in repo.list_blocks()} == first


@mock_aws
class TestFailClosed:
    def test_a_block_naming_a_missing_node_version_is_an_error_not_a_skip(self, tmp_path) -> None:
        repo = _make_repo()
        vdir = tmp_path / "blocks" / "ghost" / "1.0.0"
        vdir.mkdir(parents=True)
        (vdir / "block-manifest.json").write_text(
            json.dumps(
                {
                    "block_id": "ghost",
                    "name": "Ghost",
                    "members": [
                        {
                            "member_id": "a",
                            "node_type": "no-such-node",
                            "version": "9.9.9",
                            "alias": "a",
                        },
                        {
                            "member_id": "b",
                            "node_type": "wait-for-async-job",
                            "version": "1.0.0",
                            "alias": "b",
                        },
                    ],
                }
            )
        )
        seeded, errors = seed_blocks(tmp_path / "blocks", repo, _catalog_handles)
        assert seeded == 0
        assert len(errors) == 1 and "no-such-node@9.9.9" in errors[0]
        assert repo.get_block("ghost") is None


def _newest_t2m() -> str:
    """The newest transcribe-to-metadata version on disk — derived, so a new version
    does not need this test edited (1.2.0 pins presign-url 1.1.0)."""
    root = BLOCKS_DIR / "transcribe-to-metadata"
    return max(
        (d.name for d in root.iterdir() if d.is_dir()), key=lambda v: tuple(map(int, v.split(".")))
    )


class TestNewestVersionOnly:
    def test_one_manifest_per_block_and_it_is_the_newest(self) -> None:
        found = find_block_manifests(BLOCKS_DIR)
        ids = [m.parent.parent.name for m in found]
        assert len(ids) == len(set(ids))
        t2m = next(m for m in found if m.parent.parent.name == "transcribe-to-metadata")
        assert t2m.parent.name == _newest_t2m()

    def test_semver_not_lexical(self, tmp_path) -> None:
        for v in ("1.9.0", "1.10.0"):
            (tmp_path / "b" / v).mkdir(parents=True)
            (tmp_path / "b" / v / "block-manifest.json").write_text("{}")
        [only] = find_block_manifests(tmp_path)
        assert only.parent.name == "1.10.0"

    @mock_aws
    def test_the_seeded_block_carries_its_presets(self) -> None:
        repo = _make_repo()
        seed_blocks(BLOCKS_DIR, repo, _catalog_handles)
        t2m = repo.get_block("transcribe-to-metadata")
        assert t2m.version == _newest_t2m()
        assert [p.preset_id for p in t2m.presets] == [
            "speech-aws",
            "speech-auto-detect",
            "interview",
            "lyrics",
        ]
        # From 2.0.0 the transcription settings sit on Start Transcription (m2,
        # transcribe-submit), which has no node presets, so Interview sets them directly.
        interview = t2m.presets[2].members["m2"]
        assert interview.node_preset is None
        assert interview.configuration["diarize"] is True
        assert interview.configuration["language"] == "en-US"
