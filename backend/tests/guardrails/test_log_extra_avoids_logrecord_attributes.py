"""A logging ``extra={...}`` never names a ``LogRecord`` attribute.

``logging.Logger.makeRecord`` raises ``KeyError("Attempt to overwrite 'created' in
LogRecord")`` when ``extra`` holds a key the record already has. Unit tests that patch the
logger never see it; a real Lambda does, and the log call that was meant to record a
failure becomes the failure. That is how a TAMS connector's webhook activation on a test deployment
died in its rollback path (``extra={"created": ...}`` in ``connectors/api/webhook_flow.py``),
leaving the attempt to time out with no recorded reason.

This scans every ``extra=`` dict literal under ``backend/src`` (AST, no imports).
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"

#: The attributes a LogRecord sets itself, plus the two makeRecord also refuses.
RESERVED = frozenset(vars(logging.LogRecord("n", 0, "p", 0, "m", None, None))) | {
    "message",
    "asctime",
}


def _extra_keys(path: Path) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg == "extra" and isinstance(kw.value, ast.Dict):
                for key in kw.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        found.append((key.lineno, key.value))
    return found


def test_no_extra_key_overwrites_a_logrecord_attribute() -> None:
    offenders = [
        f"{path.relative_to(BACKEND_SRC)}:{line} extra key {key!r}"
        for path in sorted(BACKEND_SRC.rglob("*.py"))
        if ".venv" not in path.parts and "_examples" not in path.parts
        for line, key in _extra_keys(path)
        if key in RESERVED
    ]
    assert not offenders, offenders


def test_the_reserved_set_includes_created() -> None:
    assert {"created", "name", "msg", "args", "message"} <= RESERVED
