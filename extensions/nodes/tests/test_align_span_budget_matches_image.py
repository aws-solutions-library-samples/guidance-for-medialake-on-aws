"""The aligner's per-pass ceiling is written down twice; the two copies must agree.

``align-words-submit`` decides whether to split a transcript into spans, and the
``onnx-audio-inference`` image decides whether to refuse one. Both need the same number, and
they cannot share it: the node runs in a Lambda zip with the node middleware on its path, the
image is a container with onnxruntime on its, and neither can import the other.

**Nothing else catches a disagreement, and it fails in one direction silently.** If the node's
copy drifts ABOVE the image's, the node stops splitting assets the image still refuses — and
the refusal only happens after a cold start plus a 355 MB model download, once per retry. If
it drifts BELOW, every asset in the gap is split unnecessarily and silently changes answer,
because the span path normalises the waveform per crop where the single pass normalises over
the whole utterance. The first is a wasted deploy cycle; the second is a quiet parity
regression on assets that used to be fine, which is worse.

The node's budget must also stay at or under the ceiling, or planning would emit spans the
image is guaranteed to reject.

"""

from __future__ import annotations

import ast
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _NODES_ROOT.parent.parent

_IMAGE_ALIGN = _REPO_ROOT / "extensions/images/onnx-audio-inference/1.0.0/src/align.py"
_SUBMIT_HANDLER = _REPO_ROOT / "extensions/nodes/align-words-submit/1.0.0/src/handler.py"
#: The windowed path plans the same spans from a verbatim copy of the submit node's planner.
_PLAN_HANDLER = _REPO_ROOT / "extensions/nodes/align-window-plan/1.0.0/src/handler.py"


def _literal_constant(path: Path, name: str) -> float:
    """Read a module-level numeric constant WITHOUT importing the module.

    Read via ``ast`` on purpose: importing the image's ``align`` needs numpy on a path this
    suite does not set up, and importing the node needs the middleware layer. Reading the
    source is also what makes this a check on the two FILES rather than on whatever a test
    fixture happened to inject.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = list(node.targets)
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                value = node.value
                assert isinstance(value, ast.Constant), (
                    f"{name} in {path.name} is not a literal — this gate compares two "
                    "written-down numbers and cannot evaluate an expression"
                )
                return float(value.value)
    raise AssertionError(f"{name} not found in {path}")


def test_the_two_files_exist_where_this_gate_expects_them():
    """A rename that moved either file would otherwise make this pass by finding nothing."""
    assert _IMAGE_ALIGN.is_file(), _IMAGE_ALIGN
    assert _SUBMIT_HANDLER.is_file(), _SUBMIT_HANDLER
    assert _PLAN_HANDLER.is_file(), _PLAN_HANDLER


def test_the_node_restates_the_image_ceiling_exactly():
    image = _literal_constant(_IMAGE_ALIGN, "MAX_ALIGN_SECONDS_PER_PASS")
    node = _literal_constant(_SUBMIT_HANDLER, "MAX_SINGLE_PASS_SECONDS")

    assert node == image, (
        f"align-words-submit thinks the aligner can encode {node:.0f}s in one pass while "
        f"the image refuses above {image:.0f}s. Above the image's value the node stops "
        "splitting assets that will then be refused after a cold start and a 355 MB model "
        "download, once per retry; below it, assets that fit one pass get split anyway and "
        "silently change answer, because the span path normalises per crop. Change both."
    )


def test_the_default_span_budget_fits_inside_one_pass():
    ceiling = _literal_constant(_IMAGE_ALIGN, "MAX_ALIGN_SECONDS_PER_PASS")
    budget = _literal_constant(_SUBMIT_HANDLER, "DEFAULT_SPAN_SECONDS")

    assert 0 < budget <= ceiling, (
        f"the default span budget is {budget:.0f}s against a {ceiling:.0f}s per-pass "
        "ceiling — planning would emit spans the image is guaranteed to reject"
    )


def test_the_windowed_planner_restates_the_submit_nodes_budgets():
    """align-window-plan copies align-words-submit's planner; its constants must match too.

    A drift would make the windowed producer split assets the whole-asset path does not, or
    plan spans of a different length, and both are silent changes in which words get timed.
    """
    for name in ("MAX_SINGLE_PASS_SECONDS", "DEFAULT_SPAN_SECONDS", "MIN_SPAN_SECONDS"):
        submit = _literal_constant(_SUBMIT_HANDLER, name)
        plan = _literal_constant(_PLAN_HANDLER, name)
        assert plan == submit, (
            f"align-window-plan's {name} is {plan:g} but align-words-submit's is {submit:g}. "
            "The planner is a copy kept in step on purpose; change both."
        )
