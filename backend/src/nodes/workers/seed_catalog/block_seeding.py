"""Seed system blocks from ``extensions/blocks/`` — the seeder's block half.

Sibling of ``preset_seeding``. A block manifest is validated with the domain
model, its Needs/Gives are derived against the node versions the seeder has
JUST upserted (so a block can only ever describe nodes that exist in this
environment), and the system pointer is overwritten. Overwritten, not
conditionally put: system blocks have exactly one writer, and a re-run must
refresh a renamed or re-described block the same way a re-run refreshes a
node's display metadata.

Fail-closed like presets: a block that names a node version this catalog does
not carry is a catalog defect, and a green deploy that quietly drops it is
worse than a red one. Errors are collected so one run reports every bad block.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aws_lambda_powertools import Logger

try:  # Lambda layout (flat /var/task) first, package layout for tests second.
    from domain.blocks import Block, BlockOrigin, derive_ports
    from infra.block_repository import BlockRepository
    from locale_files import load_translations
except ImportError:  # pragma: no cover — exercised only under the test import path
    from nodes.domain.blocks import Block, BlockOrigin, derive_ports
    from nodes.infra.block_repository import BlockRepository
    from nodes.workers.seed_catalog.locale_files import load_translations

logger = Logger(child=True)


class BlockSeedError(Exception):
    """One or more shipped blocks failed to seed. Fails the deploy."""


def _semver(name: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in name.split("."))
    except ValueError:
        return (-1,)


def find_block_manifests(base_dir: Path) -> list[Path]:
    """The NEWEST version's manifest of each block.

    A block is one catalog row (`BLOCK#{id}`, no version in the key), so seeding
    every version would leave whichever was written last — and a lexical sort
    puts 1.10.0 before 1.9.0. Older versions stay in the tree as release history;
    members already placed from them keep their `sourceBlockVersion`.
    """
    if not base_dir.exists():
        return []
    newest: dict[str, Path] = {}
    for manifest in base_dir.glob("*/*/block-manifest.json"):
        block_dir, version_dir = manifest.parent.parent, manifest.parent
        current = newest.get(block_dir.name)
        if current is None or _semver(version_dir.name) > _semver(current.parent.name):
            newest[block_dir.name] = manifest
    return [newest[k] for k in sorted(newest)]


def seed_blocks(
    base_dir: Path,
    repo: BlockRepository,
    handles_for: Any,
) -> tuple[int, list[str]]:
    """Upsert every block under ``base_dir``. Returns (seeded, errors)."""
    seeded = 0
    errors: list[str] = []
    for manifest_path in find_block_manifests(base_dir):
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            release = _read_release(manifest_path.parent)
            block = Block.model_validate({**raw, "origin": BlockOrigin.SYSTEM.value})
            missing = [
                f"{m.node_type}@{m.version}"
                for m in block.members
                if handles_for(m.node_type, m.version) is None
            ]
            if missing:
                raise ValueError(
                    f"member node version(s) not in this catalog: {', '.join(missing)}"
                )
            inputs, outputs = derive_ports(
                block.members, block.edges, lambda t, v: handles_for(t, v) or ([], [])
            )
            block.inputs = inputs
            block.outputs = outputs
            # The newest version's text in every locale; release notes are not shown
            # for blocks, so they are not stored.
            block.translations = {
                locale: {k: v for k, v in entries.items() if k != "release.notes"}
                for locale, entries in load_translations(manifest_path.parent).items()
            }
            if release.get("released_at"):
                block.created_at = str(release["released_at"])
            repo.put_system_block(block)
            seeded += 1
            logger.info(
                "Seeded block", extra={"block_id": block.block_id, "version": block.version}
            )
        except Exception as exc:  # noqa: BLE001 — collected, reported together
            errors.append(f"{manifest_path}: {exc}")
    return seeded, errors


def _read_release(version_dir: Path) -> dict[str, Any]:
    """The staged ``release.json`` (the seeder's runtime has no YAML)."""
    path = version_dir / "release.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
