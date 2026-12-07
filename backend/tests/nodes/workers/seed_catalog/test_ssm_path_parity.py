"""Writer/reader SSM path parity — bug condition exploration test.

This module encodes **Property P1** from the bugfix spec — the invariant that the
pipeline-node catalog seeder's SSM *reader* path
(``_ssm_artifact_path_name`` in ``backend/src/nodes/workers/seed_catalog/logic.py``)
MUST be byte-for-byte identical to the *writer* path
(``SSMPaths.pipeline_node_artifact_s3_key`` in ``infra/constants.py``) for any
``(long_prefix, environment, node_id, version)`` tuple.

**This test is EXPECTED TO FAIL on the unfixed codebase.**

Bug condition C(X) element 2 from ``requirements.md``: zero SSM parameters
exist under ``/medialake-dev/pipeline-nodes/`` on a freshly deployed
environment because the reader looks under ``/medialake-dev/nodes/…`` while
the writer writes under ``/medialake-dev/pipeline-nodes/…``. That drift is
a pure-code defect observable without any AWS access — this test surfaces
it deterministically.

The failure output of this test is the "success signal" for the bug-condition
exploration phase of the bugfix workflow. Once aligns the reader path
with the writer path (changing the literal ``nodes/`` to ``pipeline-nodes/``
in ``_ssm_artifact_path_name``), this same test MUST pass unchanged — at which
point it becomes the regression guard.

Scope
-----
Deterministic case: ``RESOURCE_PREFIX=medialake``, ``ENVIRONMENT=dev``,
``node_id=send-email``, ``version=1.0.0``. A broader property-based
variant lives at ``test_ssm_path_parity_property.py``.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Load ``infra/constants.py`` by absolute path.
#
# The nodes conftest puts ``backend/src/nodes/`` on ``sys.path``, which
# registers a top-level ``infra`` package pointing at the nodes' own
# ``infra/`` subpackage (``backend/src/nodes/infra/``). That shadows the
# repo-root ``infra/`` CDK module, so ``from infra.constants import SSMPaths``
# would resolve to the wrong package here. We side-step the collision by
# loading the real ``infra/constants.py`` file by its absolute path.
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[5]
# ``infra/constants`` is a package (refactored from the former single-file
# ``constants.py``); load its ``__init__.py`` with package-aware submodule
# search locations so its relative imports resolve.
_CONSTANTS_PATH = _REPO_ROOT / "infra" / "constants" / "__init__.py"

_spec = importlib.util.spec_from_file_location(
    "medialake_infra_constants",
    _CONSTANTS_PATH,
    submodule_search_locations=[str(_CONSTANTS_PATH.parent)],
)
assert _spec is not None and _spec.loader is not None, (
    f"Could not load infra/constants at {_CONSTANTS_PATH}"
)
_constants = importlib.util.module_from_spec(_spec)
sys.modules["medialake_infra_constants"] = _constants
# ``infra/constants/__init__.py`` imports its own submodules ABSOLUTELY
# (``from constants._auth import ...``), so loading it under an alias alone is
# not enough — the interpreter must be able to resolve the name ``constants``.
# Alias the same module object under that name and put ``infra/`` on the path
# for the duration of the load. Without this the module raises
# ``ModuleNotFoundError: No module named 'constants'`` and the whole test file
# fails to COLLECT, which is how it went unnoticed: a collection error is
# reported separately from failures and is easy to read past.
sys.modules.setdefault("constants", _constants)
_INFRA_DIR = str(_REPO_ROOT / "infra")
_path_added = _INFRA_DIR not in sys.path
if _path_added:
    sys.path.insert(0, _INFRA_DIR)
try:
    _spec.loader.exec_module(_constants)
finally:
    if _path_added:
        sys.path.remove(_INFRA_DIR)
SSMPaths = _constants.SSMPaths


def _load_ssm_artifact_path_name():
    """Load the reader helper from the seeder's logic module.

    The nodes conftest arranges ``sys.path`` so ``from nodes.workers.seed_catalog.logic``
    resolves, but we prefer the stable ``backend/src`` → ``nodes.workers.…`` dotted
    import here so the test does not depend on conftest execution order.
    """
    _backend_src = _REPO_ROOT / "backend" / "src"
    if str(_backend_src) not in sys.path:
        sys.path.insert(0, str(_backend_src))
    from nodes.workers.seed_catalog.logic import (  # noqa: PLC0415
        _ssm_artifact_path_name,
    )

    return _ssm_artifact_path_name


def test_artifact_path_parity_bug_exploration(monkeypatch):
    """Reader path MUST equal writer path for the canonical deployed case.

    **EXPECTED OUTCOME on unfixed code: FAIL.** The diff produced by the
    assertion is the counterexample that confirms element 2 of the bug
    condition C(X): reader returns ``/medialake-dev/nodes/...`` where the
    writer returns ``/medialake-dev/pipeline-nodes/...``. Once the seeder's
    ``_ssm_artifact_path_name`` helper is aligned with
    ``SSMPaths.pipeline_node_artifact_s3_key`` (in the bugfix tasks
    file), this test flips to PASS and acts as the permanent regression
    guard.
    """
    # The reader reads ``RESOURCE_PREFIX`` and ``ENVIRONMENT`` from the
    # process environment. The writer takes the same values as arguments.
    # Both produce the same ``/{resource_prefix}/{environment}/…`` root.
    monkeypatch.setenv("RESOURCE_PREFIX", "medialake")
    monkeypatch.setenv("ENVIRONMENT", "dev")

    ssm_artifact_path_name = _load_ssm_artifact_path_name()

    reader_path = ssm_artifact_path_name("send-email", "1.0.0")
    writer_path = SSMPaths.pipeline_node_artifact_s3_key("medialake", "dev", "send-email", "1.0.0")

    assert reader_path == writer_path, (
        "Seeder SSM reader/writer path drift detected (bug condition C(X) "
        "element 2). Reader returned "
        f"{reader_path!r}; writer returned {writer_path!r}."
    )
