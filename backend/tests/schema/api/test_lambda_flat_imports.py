"""No module packaged into the schema API Lambda may import through the `api.` prefix.

This exists because the packaged function can fail to import **at all** while the whole suite
is green: an `api.`-prefixed import makes the schema API Lambda
(`<resource-prefix>-<environment>-schemas-api`) fail with
`Runtime.ImportModuleError: No module named 'api'`, while every schema test passes against
the same code.

The divergence is `sys.path`. The CDK asset root is `entry="backend/src/schema/api"`
(`infra/constructs/domain/schema_service.py:210`), so Lambda unpacks `handler.py`,
`app.py`, `models.py`, `permissions.py`, `preconditions.py` and `routes/` **flat** at
`/var/task` — there is no `api` package at runtime. The test suite instead puts
`backend/src/schema` on `sys.path`, where `api` *is* an importable package, so
`from api.preconditions import ...` resolves in tests and cannot resolve in production.
Nothing about that is visible from inside a test that merely imports the module successfully.

This is the same rule that makes backend domains run one process per suite — a Lambda unpacks
each function at `/var/task` with no package nesting — applied to a domain's own internals
rather than across domains. Note it is **not** a repo-wide rule: `notifications` and `uploads`
package from the *domain* root, so `from api.handler import ...` is correct there. What makes
`api.` wrong is this domain's asset root, which is why the check is scoped to the files that
actually ship in this function rather than asserted globally.

Asserted by parsing the source rather than by importing, because importing is exactly the
operation that succeeds under the test path and fails under the Lambda path.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

#: The CDK asset root for the schema API Lambda — everything below it ships flat at
#: `/var/task`. Kept as a path constant so a future asset-root change breaks this test loudly
#: instead of leaving it silently asserting the wrong rule.
_API_ROOT = Path(__file__).resolve().parents[3] / "src" / "schema" / "api"

_PACKAGED_MODULES = sorted(_API_ROOT.rglob("*.py"))


def test_the_asset_root_exists_and_is_not_empty() -> None:
    """Guards the guard: a wrong `_API_ROOT` would make every check below pass vacuously."""
    assert _API_ROOT.is_dir(), _API_ROOT
    assert len(_PACKAGED_MODULES) > 5, [p.name for p in _PACKAGED_MODULES]
    names = {p.name for p in _PACKAGED_MODULES}
    assert {"handler.py", "app.py", "preconditions.py"} <= names, sorted(names)


@pytest.mark.parametrize("module", _PACKAGED_MODULES, ids=lambda p: str(p.name))
def test_no_packaged_module_imports_through_the_api_prefix(module: Path) -> None:
    """`from api.x import y` and `import api.x` both fail at runtime; neither is allowed."""
    tree = ast.parse(module.read_text())
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            # `level > 0` is a relative import, which is a different question and legal.
            if node.level == 0 and (node.module or "").split(".")[0] == "api":
                offenders.append(f"line {node.lineno}: from {node.module} import ...")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "api":
                    offenders.append(f"line {node.lineno}: import {alias.name}")
    relative = module.relative_to(_API_ROOT.parent.parent.parent)
    assert not offenders, (
        f"{relative} imports through the `api.` prefix, which does not exist at /var/task: "
        + "; ".join(offenders)
        + ". Import the sibling flat instead (e.g. `from preconditions import compute_etag`)."
    )


def test_preconditions_is_a_flat_sibling_not_a_subpackage() -> None:
    """The concrete shape the fix depends on, stated so a move is caught here."""
    assert (_API_ROOT / "preconditions.py").is_file()
    assert not (_API_ROOT / "api").exists(), (
        "an `api/` directory under the asset root would make `api.` resolve at runtime and "
        "silently invalidate this whole test module"
    )
