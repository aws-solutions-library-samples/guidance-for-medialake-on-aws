"""Put the node's ``src`` and both Lambda layers on the path, as the Lambda has them."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve()
_REPO = _HERE.parents[5]
for path in (
    _HERE.parents[1] / "src",
    _REPO / "layers" / "node-middleware-python" / "python",
    _REPO / "layers" / "shared-utilities" / "python",
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


@pytest.fixture(autouse=True)
def _private_tempdir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give every test its own temp root, as each Lambda container has its own /tmp.

    The handler sweeps every ``stage-media-range-*`` folder under the temp root on entry,
    which is right in Lambda (one invocation per container) and wrong on a test runner:
    ``node-suites.sh`` runs this node's versions in parallel processes that share /tmp,
    so one suite's sweep deleted another's live work folder mid-test
    (``FileNotFoundError: .../stage-media-range-gev69n1n/muxed-0000.seg``).
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("tmp")))
