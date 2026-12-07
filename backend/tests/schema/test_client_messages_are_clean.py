"""Error messages returned to clients carry no internal references and no enum reprs.

Post-deployment QA found ``<VersionStatus.ACTIVE: 'active'>`` in SCHEMA-048 / SCHEMA-050
messages (an f-string ``{status!r}`` on a ``StrEnum``) and design-decision ids such as
"(D14)", "(D23.1)" and "(D23.19)" inside messages shown to users. Both are meaningless to a
caller. Comments and docstrings may keep the references; message strings may not.

Two checks:

* **Static**, over every ``raise`` in ``backend/src/schema`` (and any string assigned to a
  ``message``-like name): no decision id, story number, requirement id or finding id in a
  string literal, and no ``!r`` conversion applied to a ``status`` expression.
* **Runtime**, over every error class in ``domain/errors.py``: the default message is clean.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "src" / "schema"

#: Decision ids (D23.19), story numbers, requirement ids and findings (F-47).
_INTERNAL_REFERENCE = re.compile(
    r"\bD\d+(?:\.\d+)*[a-z]?\b|\b[Ss]tor(?:y|ies) \d|\bFR-\d+|\bF-\d+\b"
)

_MESSAGE_NAMES = re.compile(r"(message|msg|detail|reason)$", re.IGNORECASE)


def _message_expressions(tree: ast.AST) -> list[ast.expr]:
    """Arguments of every ``raise X(...)`` plus values assigned to message-like names."""
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            found.extend(node.exc.args)
            found.extend(keyword.value for keyword in node.exc.keywords)
        elif isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Name) and _MESSAGE_NAMES.search(target.id)
                for target in node.targets
            ):
                found.append(node.value)
    return found


def _violations() -> list[str]:
    problems: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(_SRC)
        for expression in _message_expressions(tree):
            for node in ast.walk(expression):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    match = _INTERNAL_REFERENCE.search(node.value)
                    if match:
                        problems.append(
                            f"{relative}:{node.lineno}: internal reference {match.group(0)!r}"
                        )
                if (
                    isinstance(node, ast.FormattedValue)
                    and node.conversion == ord("r")
                    and ast.unparse(node.value).endswith("status")
                ):
                    problems.append(
                        f"{relative}:{node.lineno}: {{{ast.unparse(node.value)}!r}} renders an "
                        "enum repr; interpolate `.value` instead"
                    )
    return problems


def test_no_client_message_carries_an_internal_reference_or_an_enum_repr():
    problems = _violations()
    assert problems == [], "\n".join(problems)


def test_the_scan_is_not_vacuous():
    """It must actually see the messages it polices."""
    count = sum(
        len(_message_expressions(ast.parse(p.read_text(encoding="utf-8"))))
        for p in _SRC.rglob("*.py")
    )
    assert count > 200


def test_the_pattern_catches_what_qa_found():
    for leaked in ("(D14)", "(D23.1)", "(D23.19)", "story 12.0", "FR-21", "F-47"):
        assert _INTERNAL_REFERENCE.search(leaked), leaked
    for fine in ("SCHEMA-060", "If-Match", "2026-11-30", "blockId@major"):
        assert not _INTERNAL_REFERENCE.search(fine), fine


def _error_classes():
    from domain import errors

    return [
        cls
        for _name, cls in inspect.getmembers(errors, inspect.isclass)
        if cls.__module__ == errors.__name__ and issubclass(cls, Exception)
    ]


@pytest.mark.parametrize("cls", _error_classes(), ids=lambda cls: cls.__name__)
def test_every_default_error_message_is_clean(cls):
    try:
        error = cls()
    except TypeError:
        pytest.skip("requires a message")
    message = str(error)
    assert "<" not in message
    assert not _INTERNAL_REFERENCE.search(message), message
