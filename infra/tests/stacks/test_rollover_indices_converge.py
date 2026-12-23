"""Every alias-fronted index registered for provisioning carries the mapping to converge.

An index template governs index CREATION only. A live write index keeps the mapping it
was born with, so a field added to a ``dynamic: strict`` template is rejected on every
deployed environment until that index happens to roll over. The provisioner closes the
gap with a per-deploy ``put_mapping`` — but only for rollover entries that pass
``mappings``. activity-events and search-telemetry had it; the Playback state/events indices
did not, and when the cause-edge fields were added every execution-state write on a test deployment
failed with ``strict_dynamic_mapping_exception`` (``cause_resolution``).

Checked over the SOURCE of the two places rollover entries are declared: synthesising
DataPlaneStack for this costs over a minute, and the property is a call-site one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[2]
SOURCES = (
    INFRA / "stacks" / "data_plane_stack.py",
    INFRA / "constructs" / "data" / "search_platform.py",
)

#: Streams that are dynamically mapped by design, so there is nothing to converge.
#: Add one only with the reason; every strict-mapped stream belongs off this list.
#: (Empty: every registered stream today is `dynamic: strict`.)
_NO_CONVERGENCE_NEEDED: set[str] = set()


def _rollover_entries() -> list[tuple[str, str, ast.Dict]]:
    found = []
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            if {"name", "alias_write", "alias_read"} <= keys:
                name = next(
                    ast.unparse(v)
                    for k, v in zip(node.keys, node.values, strict=True)
                    if isinstance(k, ast.Constant) and k.value == "name"
                )
                found.append((path.name, name, node))
    return found


def test_the_scan_finds_the_known_entries() -> None:
    """Guard the guard: a refactor that renames the keys would make this vacuous."""
    names = {name for _, name, _ in _rollover_entries()}
    assert {
        "OsConst.ACTIVITY_EVENTS_INITIAL_INDEX",
        "OsConst.PLAYBACK_STATE_INDEX",
        "OsConst.PLAYBACK_EVENTS_INITIAL_INDEX",
    } <= names, names


@pytest.mark.parametrize("entry", _rollover_entries(), ids=lambda e: f"{e[0]}:{e[1]}")
def test_the_entry_converges_its_live_index(entry) -> None:
    source, name, node = entry
    if name in _NO_CONVERGENCE_NEEDED:
        pytest.skip("dynamically mapped by design")
    keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
    assert "mappings" in keys, (
        f"{source}: rollover index {name} registers no `mappings`, so the provisioner "
        "never converges the live write index onto its template. A field added to a "
        "strict template is then rejected on every deployed environment until the "
        "index happens to roll over."
    )
