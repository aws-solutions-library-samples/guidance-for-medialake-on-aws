#!/usr/bin/env python3
"""A "profile" is never bare in a type name.

Media Lake has **two** unrelated things called a profile:

* a **SchemaProfile** — which blocks are mounted where, and the compilation unit
  (``schema/domain/records.py``)
* a **SearchProfile** — which fields a search surface enables, with what weights
  (``search/domain/profile.py`` and its Config twin)

They are owned by different services, have different lifecycles and different
storage. A bare ``Profile`` in a signature, an annotation or an import therefore
reads as whichever one the reader is currently thinking about, and both readings are
plausible — which is why the rename was rejected in favour of **qualifying
everywhere**. This script makes that rule enforceable instead of aspirational.

The failure it prevents is not a crash. It is a reviewer approving a change to the
wrong profile because the identifier did not say which, and the two are close enough
in shape (both have an id, a tenant, a revision and a status) that the diff looks
right either way.

What is checked, deliberately narrowly:

* a ``class Profile`` / ``class ProfileSomething`` definition
* a bare ``Profile`` type **annotation** or return type
* ``import Profile`` / ``from … import Profile``
* a bare ``Profile`` type alias

What is **not** checked, on purpose: local variables and parameters named
``profile``, dict keys, strings, and comments. A variable inside
``search/domain/profile.py`` called ``profile`` is unambiguous from its module, and
flagging it would make the rule noisy enough to be disabled — which costs more than
it saves.

Usage: check-profile-qualified.py [FILE ...]   (no files ⇒ scan backend/src)
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

#: The qualified names. Anything ending in one of these is fine.
_QUALIFIERS = ("SchemaProfile", "SearchProfile")

#: Names that are bare-`Profile`-shaped and must be qualified instead.
_FORBIDDEN_EXACT = {"Profile", "ProfileRecord", "ProfileModel", "ProfileDTO"}


def _is_bare(name: str) -> bool:
    if any(name.endswith(qualifier) for qualifier in _QUALIFIERS):
        return False
    return name in _FORBIDDEN_EXACT


def _annotation_names(node: ast.AST) -> list[str]:
    """Every bare identifier used in an annotation, including inside subscripts."""
    found: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.append(child.id)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            # A string annotation (`def f() -> "Profile":`). Only the whole string is
            # considered — parsing it as an expression would flag `list["Profile"]`
            # twice and report the same line for both.
            found.append(child.value.strip("\"' "))
    return found


def check_file(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return []

    problems: list[str] = []

    def report(line: int, what: str, name: str) -> None:
        problems.append(
            f"{path}:{line}: {what} {name!r} is a bare 'Profile'. Media Lake has two "
            "unrelated profiles — a SchemaProfile (which blocks mount where) and a "
            "SearchProfile (which fields a surface enables). Name which one: a bare "
            "Profile reads as whichever the reader has in mind, and both readings are "
            "plausible."
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and _is_bare(node.name):
            report(node.lineno, "class", node.name)

        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                # The *bound* name is what the rest of the file reads, so an
                # `import Profile as SearchProfile` is already unambiguous.
                bound = alias.asname or alias.name.rsplit(".", 1)[-1]
                if _is_bare(bound):
                    report(node.lineno, "import of", bound)

        elif isinstance(node, ast.AnnAssign):
            if node.annotation is not None:
                for name in _annotation_names(node.annotation):
                    if _is_bare(name):
                        report(node.lineno, "annotation", name)
            # A bare type alias: `Profile = SearchProfile`.
            if isinstance(node.target, ast.Name) and _is_bare(node.target.id):
                report(node.lineno, "type alias", node.target.id)

        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and _is_bare(target.id)
                    and isinstance(node.value, (ast.Name, ast.Subscript, ast.Attribute))
                ):
                    report(node.lineno, "type alias", target.id)

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotations = [
                argument.annotation
                for argument in [
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                ]
                if argument.annotation is not None
            ]
            if node.returns is not None:
                annotations.append(node.returns)
            for annotation in annotations:
                for name in _annotation_names(annotation):
                    if _is_bare(name):
                        report(annotation.lineno, "annotation", name)

    return problems


#: Directories that are not ours. `backend/src/auth/custom_authorizer/.venv` ships a
#: vendored `werkzeug` whose profiler imports `cProfile.Profile` — a third party's
#: naming is not ours to fix, and a rule that fails on it would be turned off.
_EXCLUDED_PARTS = frozenset({"__pycache__", ".venv", "node_modules", "site-packages", "build"})


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv[1:] if a.endswith(".py")]
    if not paths:
        root = Path(__file__).resolve().parents[2]
        paths = sorted((root / "backend/src").rglob("*.py"))

    problems: list[str] = []
    for path in paths:
        if _EXCLUDED_PARTS & set(path.parts):
            continue
        problems.extend(check_file(path))

    if problems:
        print("Bare 'Profile' type names found:\n", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        print(
            f"\n{len(problems)} problem(s). Use SchemaProfile or SearchProfile.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
