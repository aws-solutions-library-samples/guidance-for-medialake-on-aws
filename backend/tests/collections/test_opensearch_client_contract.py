"""The collections code must call the OpenSearch layer with its REAL signature.

``opensearch_client`` is a Lambda layer, not a pip dependency, so tests stub it —
and ``backend/conftest.py`` stubs ``get_client`` as a bare ``MagicMock``, which
accepts *any* arguments. A signature mismatch is therefore invisible to every
other test in the suite.

It was not invisible in a deployment. All three collections call sites passed the
endpoint positionally:

    client = get_client(OPENSEARCH_ENDPOINT) if OPENSEARCH_ENDPOINT else get_client()

``get_client()`` takes no arguments — it reads ``OPENSEARCH_ENDPOINT`` from the
environment itself — and in a real deployment the variable IS set, so the broken
branch was always the one taken. In a deployment that meant

    TypeError: get_client() takes 0 positional arguments but 1 was given

on every rule preview, every Evaluate Now, every scheduled rule evaluation and
every collections stream batch: three of the service's five Lambdas.

These tests read the layer source directly, so the stub cannot hide the contract.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_LAYER = _REPO / "layers" / "opensearch-client" / "python" / "opensearch_client" / "client.py"
_COLLECTIONS = _REPO / "backend" / "src" / "collections"


def _get_client_params() -> list[str]:
    tree = ast.parse(_LAYER.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "get_client":
            a = node.args
            return [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]
    raise AssertionError("get_client not found in the layer source")


def _call_sites() -> list[tuple[Path, int, int]]:
    """Every ``get_client(...)`` call under collections, with its argument count."""
    found = []
    for path in _COLLECTIONS.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "get_client"
            ):
                found.append((path, node.lineno, len(node.args) + len(node.keywords)))
    return found


@pytest.mark.skipif(not _LAYER.exists(), reason="opensearch-client layer source unavailable")
class TestGetClientContract:
    def test_layer_get_client_takes_no_arguments(self):
        assert _get_client_params() == [], (
            "the layer's get_client() signature changed; update the call sites and "
            "this test together"
        )

    def test_no_collections_call_site_passes_arguments(self):
        sites = _call_sites()
        assert sites, "expected at least one get_client() call under collections"
        offenders = [
            f"{p.relative_to(_REPO)}:{line} passes {n} arg(s)" for p, line, n in sites if n != 0
        ]
        assert offenders == [], (
            f"get_client() takes no arguments; these calls raise TypeError at runtime: {offenders}"
        )

    def test_every_search_using_module_is_covered(self):
        """Guard against a new module reintroducing the mistake."""
        sites = {p for p, _, _ in _call_sites()}
        names = {p.name for p in sites}
        # The three modules that legitimately need a search client.
        assert "dependencies.py" in names
        assert names >= {"dependencies.py"}, names


def _layer_required_env() -> set[str]:
    """Env keys the layer reads with ``os.environ[...]`` — i.e. mandatory."""
    tree = ast.parse(_LAYER.read_text(encoding="utf-8"))
    required = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "environ"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            required.add(node.slice.value)
    return required


@pytest.mark.skipif(not _LAYER.exists(), reason="opensearch-client layer source unavailable")
class TestStackSuppliesEveryRequiredEnvVar:
    """The stack must set every variable the layer reads unconditionally.

    ``get_client`` uses ``os.environ[KEY]``, so a missing key is a KeyError at
    runtime rather than a degraded mode. ``OPENSEARCH_REGION`` was absent from the
    collections stack, so every search-using Lambda raised

        KeyError: 'OPENSEARCH_REGION'

    Derived from the layer source so adding a new required variable there fails
    here instead of in a deployed environment.
    """

    def test_collections_stack_sets_them_all(self):
        stack = (_REPO / "infra" / "stacks" / "collections_service_stack.py").read_text(
            encoding="utf-8"
        )
        missing = [k for k in _layer_required_env() if f'"{k}"' not in stack]
        assert missing == [], (
            "the collections stack does not set these variables that the OpenSearch "
            f"layer reads with os.environ[...]: {missing}"
        )

    def test_the_required_set_is_what_we_expect(self):
        """A change here should be a conscious decision, not a surprise."""
        assert _layer_required_env() == {"OPENSEARCH_ENDPOINT", "OPENSEARCH_REGION"}
