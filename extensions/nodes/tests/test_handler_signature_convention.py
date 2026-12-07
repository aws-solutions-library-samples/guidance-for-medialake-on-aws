"""Every node's ``handler`` must take ``(NodeContext, NodeInput)`` in that ORDER.

The middleware calls the wrapped function positionally — ``func(ctx, inputs)``
(``node_middleware/decorator.py``). It inspects the signature only to count positional
parameters (one → ``func(ctx)``), never to match names. So a handler declared
``def handler(node_input: NodeInput, context: NodeContext)`` receives the context in the
slot it calls ``node_input`` and fails on first use with
``'NodeContext' object has no attribute 'data'``.

**Nothing else catches this.** The annotations are locally consistent, ruff and mypy see a
function whose parameters are simply named and typed, and a node's own tests routinely
exercise the pure helpers rather than the decorated entry point — so the node imports,
passes its suite, deploys, and fails on its first real invocation.

``shot-plan``, ``shot-embed`` and ``shot-detect`` all shipped reversed. Found when
``shot-detection-pipeline`` finally ran far enough to reach ``shot_plan``, after the
extraction fan-out succeeded — which is to say, found by a live execution and nothing
earlier. This checks every shipped node at once, which is the only proportionate response to
a defect class that is invisible per-node.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent

#: A version directory looks like ``1.2.3``.
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def _python_handlers() -> list[Path]:
    """Every ``<node>/<version>/src/handler.py`` in the extension tree."""
    found: list[Path] = []
    for node_dir in sorted(p for p in _NODES_ROOT.iterdir() if p.is_dir()):
        for version_dir in sorted(p for p in node_dir.iterdir() if p.is_dir()):
            if not _VERSION.match(version_dir.name):
                continue
            handler = version_dir / "src" / "handler.py"
            if handler.is_file():
                found.append(handler)
    return found


def _decorated_handler(source: str) -> ast.FunctionDef | None:
    """The ``handler`` function decorated with ``@node_handler``, if present."""
    tree = ast.parse(source)
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "handler":
            continue
        for decorator in node.decorator_list:
            name = (
                decorator.id
                if isinstance(decorator, ast.Name)
                else getattr(decorator, "attr", None)
                if isinstance(decorator, ast.Attribute)
                else getattr(getattr(decorator, "func", None), "id", None)
            )
            if name == "node_handler":
                return node
    return None


def _annotation_name(arg: ast.arg) -> str:
    annotation = arg.annotation
    if annotation is None:
        return ""
    if isinstance(annotation, ast.Name):
        return annotation.id
    if isinstance(annotation, ast.Attribute):
        return annotation.attr
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return annotation.value.strip("\"'").rsplit(".", 1)[-1]
    return ""


def test_there_are_python_handlers_to_check() -> None:
    """Guard against the walk silently finding nothing."""
    assert len(_python_handlers()) >= 20


@pytest.mark.parametrize(
    "handler_path",
    _python_handlers(),
    ids=lambda p: f"{p.parents[2].name}/{p.parents[1].name}",
)
def test_the_handler_takes_context_first(handler_path: Path) -> None:
    """``func(ctx, inputs)`` is positional, so the FIRST parameter must be the context."""
    function = _decorated_handler(handler_path.read_text(encoding="utf-8"))
    if function is None:
        pytest.skip("no @node_handler-decorated handler in this module")

    positional = [a for a in function.args.args if a.arg != "self"]
    if len(positional) < 2:
        pytest.skip("single-argument handler — the middleware calls func(ctx) instead")

    first, second = _annotation_name(positional[0]), _annotation_name(positional[1])
    if not first and not second:
        pytest.skip("handler parameters are unannotated; nothing to compare")

    assert first != "NodeInput", (
        f"{handler_path.parents[2].name}/{handler_path.parents[1].name}: handler's first "
        f"parameter is annotated {first!r} and the second {second!r}. The middleware calls "
        "func(ctx, inputs) POSITIONALLY, so this receives a NodeContext where it expects a "
        "NodeInput and fails on first use with \"'NodeContext' object has no attribute "
        "'data'\". Declare it (context, node_input)."
    )
    if first:
        assert first == "NodeContext", (
            f"expected the first parameter to be NodeContext, got {first!r}"
        )
