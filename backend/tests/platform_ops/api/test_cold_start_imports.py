"""The observability read path must not import the console's heavy clients.

Every request to this Lambda pays its cold-start import cost, and the observability
reads are the page an operator actually waits on. Measured on the deployed stack,
init was ~1.7-2.0s and *every* request in a page load was a cold start — five
concurrent requests landing in five separate containers, with no provisioned
concurrency to give them a warm floor. So init is not an occasional tax here; it is
part of the latency of the common case.

``handler.py`` imports every route module at module scope, because that is how the
Powertools resolver learns the routes. That means importing the handler transitively
imported ``routes.opensearch`` -> ``services.opensearch_console`` -> ``opensearchpy``
and ``routes.neptune`` -> ``services.neptune_console`` -> ``neptune_client`` (which
pulls in an async HTTP stack). None of that is reachable from the timeline, health,
metrics or queue reads.

These tests pin the boundary rather than the saving. A wall-clock assertion on import
time would be flaky on shared CI, whereas "did this module land in ``sys.modules``"
is exact, and it is the thing that actually regresses: the natural way to write either
console adapter is a module-scope import, so without a test the next edit silently
puts the cost back.

The console still works — the imports moved into the functions that use the clients,
so they happen on the first console request and are cached in ``sys.modules``
thereafter. A console query is an explicit operator action, not a page load.

**Why a subprocess.** Two reasons, both fatal to an in-process version. By the time
this module runs, the rest of the suite has imported the console adapters, so this
interpreter's ``sys.modules`` says nothing about what the read path pulls in. And the
root ``conftest.py`` *stubs* ``opensearchpy`` / ``opensearch_client`` into
``sys.modules`` when they are not installed, so the names are present before any
import under test happens. A clean interpreter is the only honest measurement.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PLATFORM_OPS_SRC = _REPO_ROOT / "backend" / "src" / "platform_ops"
_PLATFORM_OPS_API = _PLATFORM_OPS_SRC / "api"
_SHARED_UTILITIES = _REPO_ROOT / "layers" / "shared-utilities" / "python"

#: The packages the console needs and the read path does not.
#:
#: Deliberately *not* put on the probe's ``sys.path``, and deliberately not stubbed.
#: If the read path still imports one, the probe raises ``ModuleNotFoundError`` naming
#: it and the test fails with that name — which is a clearer regression signal than a
#: set-membership assertion, and covers the case where the module happens to be
#: installed in the environment as a real dependency.
_CONSOLE_ONLY_MODULES = ("opensearchpy", "opensearch_client", "neptune_client")

_PROBE = """
import json, sys

sys.path[:0] = {paths!r}

watched = {watched!r}
try:
    {statement}
except BaseException as exc:  # noqa: BLE001 - reported to the parent, not handled
    print(json.dumps({{"ok": False, "error": f"{{type(exc).__name__}}: {{exc}}"}}))
else:
    print(json.dumps({{"ok": True, "loaded": [n for n in watched if n in sys.modules]}}))
"""


def _import_probe(statement: str) -> set[str]:
    """Run ``statement`` in a clean interpreter; return which console modules loaded."""
    source = textwrap.dedent(
        _PROBE.format(
            paths=[str(_PLATFORM_OPS_API), str(_PLATFORM_OPS_SRC), str(_SHARED_UTILITIES)],
            watched=_CONSOLE_ONLY_MODULES,
            statement=statement,
        )
    )
    result = subprocess.run(
        [sys.executable, "-c", source],
        capture_output=True,
        text=True,
        check=False,
    )
    stdout = result.stdout.strip()
    if result.returncode != 0 or not stdout:
        pytest.skip(
            "import probe could not run in this environment: "
            f"{(result.stderr or 'no output').strip()[-400:]}"
        )

    report = json.loads(stdout.splitlines()[-1])
    if not report["ok"]:
        # A missing console module here is the regression, not an environment problem:
        # the read path reached for something it should no longer touch.
        pytest.fail(f"{statement!r} failed to import cleanly: {report['error']}")
    return set(report["loaded"])


class TestTheReadPathStaysLight:
    def test_importing_the_health_composer_pulls_in_no_console_client(self):
        """The composer is what the timeline, health and metrics reads all go through."""
        assert _import_probe("import services.health_service") == set()

    def test_importing_the_marker_service_pulls_in_no_console_client(self):
        assert _import_probe("import services.deploy_markers") == set()

    @pytest.mark.parametrize(
        "module_name", ["opensearch_console", "neptune_console", "s3vectors_console"]
    )
    def test_importing_a_console_adapter_alone_pulls_in_no_client_either(self, module_name):
        """The adapters themselves must stay importable without the clients present.

        This is the assertion that fails if either import moves back to module scope.
        ``handler.py`` imports both adapters at cold start, so a module-scope client
        import there is exactly the regression — and it would also make the adapters
        unimportable without the layers, which the ``services`` package docstring
        already asks them to avoid.
        """
        assert _import_probe(f"import services.{module_name}") == set()
