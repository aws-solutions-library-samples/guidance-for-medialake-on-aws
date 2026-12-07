"""No node may put a reserved ``LogRecord`` attribute into ``extra={...}``.

``logging`` does not drop a colliding key — it raises
``KeyError: "Attempt to overwrite 'name' in LogRecord"`` from
``Logger.makeRecord``. A log line is usually the LAST thing a code path does, so the
exception surfaces *after* the work committed: ``identity-apply`` logged
``extra={"name": name}`` immediately after ``POST /entities`` returned, so the identity
was created, the node then failed, the middleware retried, the mint converged
idempotently on the same identity, and it failed again — until the run failed reporting
that nothing had been named while every reviewer's decision had in fact been applied.

**Nothing else catches this.** The dict is valid Python, the key is a plausible name,
ruff and mypy see a dict literal, and a node's own tests inject a ``MagicMock`` logger —
which accepts any kwargs and asserts nothing — so the node imports, passes its suite,
deploys, and fails on the first invocation that reaches the line. Found by a live
execution, twice: `identity-apply` here and the same key in `speaker-identify`, which had
not yet run far enough to hit it.

Checked across every node at once, which is the only proportionate response to a defect
class that is invisible per-node.
"""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent

#: A version directory looks like ``1.2.3``.
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

#: Attributes ``logging.LogRecord`` sets itself. Derived from a real record rather than
#: hard-coded, so a future Python that adds one (``taskName`` arrived in 3.12) is covered
#: without anyone remembering to update a list.
_RESERVED: frozenset[str] = frozenset(
    vars(
        logging.LogRecord(
            name="probe",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="",
            args=(),
            exc_info=None,
        )
    )
) | {"message", "asctime"}


def _node_sources() -> list[Path]:
    """Every ``.py`` under ``<node>/<version>/src/`` in the extension tree."""
    found: list[Path] = []
    for node_dir in sorted(p for p in _NODES_ROOT.iterdir() if p.is_dir()):
        for version_dir in sorted(p for p in node_dir.iterdir() if p.is_dir()):
            if not _VERSION.match(version_dir.name):
                continue
            found.extend(sorted((version_dir / "src").rglob("*.py")))
    return found


def _reserved_extra_keys(source: str) -> list[tuple[int, str]]:
    """Every ``extra={...}`` key in ``source`` that ``LogRecord`` already owns."""
    offenders: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                continue
            for key in keyword.value.keys:
                if (
                    isinstance(key, ast.Constant)
                    and isinstance(key.value, str)
                    and key.value in _RESERVED
                ):
                    offenders.append((key.lineno, key.value))
    return offenders


def test_the_reserved_set_was_actually_derived() -> None:
    """Guard against an empty set making every assertion below vacuous."""
    assert {"name", "message", "module", "lineno", "args"} <= _RESERVED


def test_there_are_node_sources_to_check() -> None:
    """Guard against the walk silently finding nothing."""
    assert len(_node_sources()) >= 20


@pytest.mark.parametrize(
    "source_path",
    _node_sources(),
    ids=lambda p: f"{p.parents[2].name}/{p.parents[1].name}/{p.name}",
)
def test_no_reserved_logrecord_key_in_extra(source_path: Path) -> None:
    offenders = _reserved_extra_keys(source_path.read_text(encoding="utf-8"))
    assert not offenders, (
        f"{source_path} passes reserved LogRecord attribute(s) in extra={{...}}: "
        + ", ".join(f"line {line}: {key!r}" for line, key in offenders)
        + ". logging raises KeyError rather than dropping these, and the raise lands "
        "after whatever the line was reporting on already happened. Rename the key "
        "(e.g. 'name' -> 'entity_name')."
    )


def test_the_check_detects_a_known_offender() -> None:
    """The exact shape that failed on a test deployment, so a broken walk cannot pass silently."""
    offenders = _reserved_extra_keys('log.info("minted", extra={"entity_id": e, "name": n})\n')
    assert offenders == [(1, "name")]


def test_a_safe_extra_is_not_flagged() -> None:
    assert (
        _reserved_extra_keys('log.info("minted", extra={"entity_id": e, "entity_name": n})\n') == []
    )
