"""Every node that submits a Models Service job must name the SAME event source.

``wait-for-async-job`` registers a wait keyed on the ``event_source`` its upstream reports,
and the Models Service publishes completions under one fixed source. The two only meet if
the submit node spells that source exactly as the service does — and nine nodes were each
carrying their own copy of the string with nothing checking they agreed.

**Nothing else catches a wrong value.** The node imports, its own suite passes (the constant
is just a string), the pipeline validates, the job runs to completion and succeeds — and the
execution then parks on the wait until it times out, because the resume event was published
under a source nobody is listening for. There is no error anywhere: the ASR logs a good
transcript, the async worker logs "Job completed successfully", and the state machine sits in
``wait_transcribe`` looking like a slow model.

``transcribe-speech-submit`` shipped with ``"models.job"`` instead of
``"media-lake.models"`` — written from memory rather than copied — and cost a full
deploy-and-run cycle to find. This checks every submitter at once, which is the proportionate
response to a defect class that is invisible per-node and only shows up as a hang.

"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent

_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

#: The source the Models Service publishes job completions under.
#:
#: Asserted as a literal rather than imported from one node, so that a node "agreeing with
#: the others" cannot mean all of them drifting together.
EXPECTED_EVENT_SOURCE = "media-lake.models"

CONSTANT_NAME = "MODELS_EVENT_SOURCE"


def _handlers() -> list[Path]:
    found: list[Path] = []
    for node_dir in sorted(p for p in _NODES_ROOT.iterdir() if p.is_dir()):
        for version_dir in sorted(p for p in node_dir.iterdir() if p.is_dir()):
            if not _VERSION.match(version_dir.name):
                continue
            handler = version_dir / "src" / "handler.py"
            if handler.is_file():
                found.append(handler)
    return found


def _declared_event_source(path: Path) -> str | None:
    """The module-level ``MODELS_EVENT_SOURCE`` string literal, or None if absent.

    Read with ``ast`` rather than by importing: a node's handler pulls in the middleware layer
    and its siblings at import time, and this test must be able to read all of them in one
    process without their top-level imports colliding.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:  # pragma: no cover - a broken node fails its own suite
        return None
    for node in tree.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        for target in targets:
            if not isinstance(target, ast.Name) or target.id != CONSTANT_NAME:
                continue
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
    return None


def test_every_submitter_agrees_on_the_event_source():
    wrong = {
        str(path.relative_to(_NODES_ROOT)): declared
        for path in _handlers()
        if (declared := _declared_event_source(path)) is not None
        and declared != EXPECTED_EVENT_SOURCE
    }

    assert not wrong, (
        f"these nodes name an event source other than {EXPECTED_EVENT_SOURCE!r}: {wrong}. "
        "wait-for-async-job registers on this value and the Models Service publishes under "
        "it, so a mismatch parks the execution on the wait forever with no error anywhere — "
        "the job succeeds and the resume event goes to a source nobody listens for."
    )


def test_the_check_is_actually_finding_submitters():
    """Guards the test itself. An AST walk that silently matched nothing would pass forever
    while every node drifted."""
    declared = [p for p in _handlers() if _declared_event_source(p) is not None]

    assert len(declared) >= 8, (
        f"only {len(declared)} node(s) declare {CONSTANT_NAME}; the async submitters were "
        "renamed or the constant moved, and this test is no longer looking at them."
    )
