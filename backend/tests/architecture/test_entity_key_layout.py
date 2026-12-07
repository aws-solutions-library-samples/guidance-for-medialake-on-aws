"""The single-table entity layout and its old routes are gone.

The entity domain moved from one tenant-rooted table (``PK=TENANT#t``,
``SK=ENTITY#e|META#NS#…|REL#…|RELIN#…|EFACE#…``) to an entity-rooted data table
plus a control table, with every key built by ``shared_utilities.entity_keys``.
There is no compatibility layer, so a reader that still builds an old key reads an
empty table and silently returns nothing. This test is the backstop.

``PENDING`` is the rewrite checklist: files known to still use the old layout. It
may only shrink. A file not in it that uses an old token fails; a file in it that
no longer does fails too, so the list cannot go stale. When it is empty, delete it.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

ROOTS = (
    REPO / "backend" / "src",
    REPO / "layers",
    REPO / "scripts",
    REPO / "infra" / "stacks",
    REPO / "infra" / "constructs",
    REPO / "infra" / "constants",
    REPO / "frontend" / "src",
)

#: Each token names an old key shape, the old table, or a removed route.
TOKENS: dict[str, re.Pattern[str]] = {
    "old entity sort key": re.compile(
        r"""["']ENTITY#["']|f["']ENTITY#\{entity|SK["']?\s*[:=]\s*f?["']ENTITY#"""
    ),
    "old relationship reverse row": re.compile(r"RELIN#"),
    "old identity prefixes": re.compile(r"\b(EPROFILE|EFACE|EROLLUP|ERUNC|EEVIDENCE|EART|NEGC)\b"),
    "old single table env": re.compile(r"\bENTITIES_TABLE_NAME\b"),
    "old asset-relationship route": re.compile(r"/entities/asset/"),
    "old negative-constraint route": re.compile(r"negative-constraints|negativeConstraints"),
}

#: Tokens that other domains legitimately use for their own tables, checked only in
#: the entity domain and its direct readers.
ENTITY_ONLY: dict[str, re.Pattern[str]] = {
    "old metadata key": re.compile(r"META#NS#"),
    "old browse index": re.compile(r"""["']GSI1(PK|SK)?["']"""),
    "relationship counter writes": re.compile(r"_bump_count|_endpoint_bumps"),
}
ENTITY_SCOPE = (
    "backend/src/entities/",
    "backend/src/assets/infra/entity_links.py",
    "backend/src/reviews/infra/entities_client.py",
    "infra/stacks/entity_service_stack.py",
    "frontend/src/features/entities/",
)

SUFFIXES = {".py", ".ts", ".tsx"}

#: Not the entity layout: other domains' own keys that happen to share a token.
EXEMPT: frozenset[str] = frozenset(
    {
        # ``ref_key`` encodes an EntityRef as a sortable string; it is not a table key.
        "layers/shared-utilities/python/shared_utilities/refs.py",
        "layers/node-middleware-python/python/medialake_node_core/refs.py",
        # This test's own inventory of the old tokens.
        "backend/tests/architecture/test_entity_key_layout.py",
        # The new layout's own enumeration-index sort key is ``ENTITY#{id}``.
        "layers/shared-utilities/python/shared_utilities/entity_keys.py",
    }
)

PENDING: frozenset[str] = frozenset({})


def _scan() -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {}
    for root in ROOTS:
        for path in root.rglob("*"):
            if path.suffix not in SUFFIXES or not path.is_file():
                continue
            parts = set(path.parts)
            if parts & {
                "node_modules",
                ".venv",
                "dist",
                "__pycache__",
                "cdk.out",
                "tests",
                "__tests__",
            }:
                continue
            if path.name.startswith("test_") or ".test." in path.name:
                continue
            rel = path.relative_to(REPO).as_posix()
            if rel in EXEMPT:
                continue
            text = path.read_text(errors="replace")
            found = [name for name, pattern in TOKENS.items() if pattern.search(text)]
            if rel.startswith(ENTITY_SCOPE):
                found += [name for name, pattern in ENTITY_ONLY.items() if pattern.search(text)]
            if found:
                hits[rel] = found
    return hits


def test_no_new_use_of_the_old_layout():
    offenders = {f: t for f, t in _scan().items() if f not in PENDING}
    assert not offenders, (
        "These files use the removed single-table entity layout or old routes; "
        "build keys with shared_utilities.entity_keys instead:\n"
        + "\n".join(f"  {f}: {', '.join(t)}" for f, t in sorted(offenders.items()))
    )


def test_pending_list_only_shrinks():
    hits = _scan()
    stale = sorted(f for f in PENDING if f not in hits)
    assert not stale, "Remove these rewritten files from PENDING:\n" + "\n".join(
        f"  {f}" for f in stale
    )


#: Entity-partition row families and the module that writes each, so a key builder
#: nobody calls (``RUN#`` was one) fails here instead of shipping unwritten.
WRITERS: dict[str, tuple[str, ...]] = {
    "run_sk": ("backend/src/entities/infra/entity_writes.py",),
    "act_sk": ("backend/src/entities/infra/entity_writes.py",),
    "core_version_sk": ("backend/src/entities/infra/entity_writes.py",),
}


def test_every_row_family_has_a_writer():
    missing = []
    for builder, files in WRITERS.items():
        for name in files:
            text = (REPO / name).read_text(encoding="utf-8")
            if not re.search(rf"\bek\.{builder}\(", text):
                missing.append(f"{builder} is not called from {name}")
    assert not missing, "\n".join(missing)


if __name__ == "__main__":  # pragma: no cover - regenerates the checklist
    for name in sorted(_scan()):
        print(f'        "{name}",')
