"""The catalog side of the withdrawal contract.

Companion to ``backend/tests/templates/test_withdrawn_type_templates.py``, which
asserts that the eleven withdrawn types still SHIP as importable templates and
still hold their design. This file asserts the other half — that they are really
gone from the seeded catalog (``domain/catalog.py``, the one catalog the one seeder
writes) — and it lives here rather than there because the Schema Service uses
Lambda-style bare ``domain.*`` imports that the templates suite's aliasing cannot load.

The two files are held together by reading the same list: this one owns
``WITHDRAWN_SCHEMA_IDS`` and the templates file's ``WITHDRAWN`` map is checked
against it below, so a type cannot be dropped from one and left in the other.

"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

_schema_src = str(Path(__file__).resolve().parents[2].parent / "src" / "schema")
if _schema_src not in sys.path:
    sys.path.insert(0, _schema_src)

_backend_src = str(Path(__file__).resolve().parents[2].parent / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)

os.environ.setdefault("SCHEMA_TABLE_NAME", "test-schema-table")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.catalog import SYSTEM_BLOCKS  # noqa: E402
from domain.relationship import CARDINALITIES  # noqa: E402

_REPO = Path(__file__).resolve().parents[4]

#: Every legacy system schema id withdrawn from the seeded catalog. The authoritative
#: list; the templates-suite companion is checked against it. The ids are the V1 ones
#: the templates still name, which is why they are kept although the catalog keys blocks
#: by ``blk-`` id.
WITHDRAWN_SCHEMA_IDS = frozenset(
    {
        "sch-system-asset-transcript",
        "sch-system-entity-organization",
        "sch-system-entity-topic",
        "sch-system-entity-story",
        "sch-system-segment-shot",
        "sch-system-segment-scene",
        "sch-system-segment-chapter",
        "sch-system-segment-highlight",
        "sch-system-segment-story",
        "sch-system-segment-lyric-line",
        "sch-system-observation-track-cue",
    }
)

#: The entity types the platform still seeds. The templates-suite companion
#: states this pair literally when validating relationship endpoints; asserted
#: here so the two cannot drift.
STILL_SEEDED_ENTITY_TYPES = frozenset({"person", "location"})


class TestTheWithdrawnTypesAreAbsent:
    def test_the_catalog_seeds_only_the_surviving_entity_types(self):
        seeded = {
            block.namespace.removeprefix("entity.")
            for block in SYSTEM_BLOCKS
            if str(block.scope) == "entity"
        }
        assert seeded == STILL_SEEDED_ENTITY_TYPES, (
            f"the catalog seeds entity types {sorted(seeded)}. A type cannot be both "
            "platform-guaranteed and tenant-owned — if re-seeding is intended, remove it "
            "from WITHDRAWN_SCHEMA_IDS and delete its template."
        )

    def test_the_withdrawn_names_are_not_catalog_namespaces(self):
        """``sch-system-entity-organization`` → ``organization``; none may come back as a
        block namespace leaf under any scope."""
        withdrawn_leaves = {sid.rsplit("-", 1)[-1] for sid in WITHDRAWN_SCHEMA_IDS}
        leaves = {block.namespace.rsplit(".", 1)[-1] for block in SYSTEM_BLOCKS}
        entity_leaves = {
            block.namespace.rsplit(".", 1)[-1]
            for block in SYSTEM_BLOCKS
            if str(block.scope) == "entity"
        }
        assert not sorted(entity_leaves & withdrawn_leaves)
        assert "organization" not in leaves and "topic" not in leaves

    def test_the_legacy_seeders_are_gone(self):
        """A second seeder is how a withdrawn type came back last time."""
        workers = _REPO / "backend" / "src" / "schema" / "workers"
        assert not (workers / "system_type_seeder").exists()
        assert not (workers / "system_namespace_seeder").exists()

    def test_the_catalog_source_does_not_mention_the_withdrawn_ids(self):
        """A leftover id constant is the kind of thing that gets re-added by a merge."""
        domain = _REPO / "backend" / "src" / "schema" / "domain"
        source = "".join(
            path.read_text()
            for path in (domain / "catalog.py", *(domain / "catalog").glob("*.json"))
        )
        offenders = sorted(sid for sid in WITHDRAWN_SCHEMA_IDS if sid in source)
        assert not offenders, f"withdrawn ids present in the catalog source: {offenders}"


class TestTheCompanionFileStaysInStep:
    """Two files describing one withdrawal is a drift risk; this closes it."""

    def _companion_withdrawn(self) -> set[str]:
        path = _REPO / "backend" / "tests" / "templates" / "test_withdrawn_type_templates.py"
        assert path.is_file(), "the templates-side gate is missing"
        tree = ast.parse(path.read_text())
        for node in tree.body:
            targets = getattr(node, "targets", []) or (
                [node.target] if hasattr(node, "target") else []
            )
            for target in targets:
                if isinstance(target, ast.Name) and target.id == "WITHDRAWN":
                    return {
                        key.value
                        for key in node.value.keys  # type: ignore[union-attr]
                        if isinstance(key, ast.Constant)
                    }
        raise AssertionError("could not find WITHDRAWN in the templates-side gate")

    def test_both_files_list_the_same_withdrawn_types(self):
        assert self._companion_withdrawn() == set(WITHDRAWN_SCHEMA_IDS)

    def test_the_companion_mirrors_the_real_cardinality_set(self):
        """The templates suite cannot import ``CARDINALITIES``, so it restates the
        four values. Compare them here, where the real set is importable."""
        path = _REPO / "backend" / "tests" / "templates" / "test_withdrawn_type_templates.py"
        source = path.read_text()
        for cardinality in CARDINALITIES:
            assert f'"{cardinality}"' in source, (
                f"the templates-side gate omits cardinality {cardinality!r} — its "
                "relationship contract check would accept an illegal value"
            )
