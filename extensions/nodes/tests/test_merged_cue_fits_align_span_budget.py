"""The longest cue transcription may PRODUCE bounds the longest span alignment can PLAN.

Three numbers in three files have to stay ordered, and nothing else checks the chain:

* ``transcribe-speech`` merges cues whose gap is under a threshold. The merge is transitive,
  so the only thing limiting the result is its own ``DEFAULT_MAX_MERGED_CUE_SECONDS``.
* ``align-words-submit`` groups those cues into spans and cuts ONLY at cue boundaries, so the
  longest cue it receives is a FLOOR on its longest span — its ``DEFAULT_SPAN_SECONDS`` budget
  cannot be honoured for a cue that is already longer.
* the ``onnx-audio-inference`` image refuses any span over ``MAX_ALIGN_SECONDS_PER_PASS``.

So ``max merged cue <= span budget <= per-pass ceiling`` must hold. It is a real failure, not
a hypothetical one: with the merge unbounded, a 4.2 GiB broadcast news programme produced cues
of 132 s, 106 s and 88 s, the span planner could not cut inside the 132 s one, and the run died
at the alignment wait with "aligning 132.0s in one pass exceeds the 120s this function can
encode" — after twelve minutes of successful work, and identically on every retry.

Raising the merge cap above the span budget re-opens exactly that, and it fails LATE and
expensively: after ASR, in the aligner, on long assets only. A unit test inside either node
cannot see the relationship because neither node can import the other.

"""

from __future__ import annotations

import ast
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _NODES_ROOT.parent.parent

_IMAGE_ALIGN = _REPO_ROOT / "extensions/images/onnx-audio-inference/1.0.0/src/align.py"
_SUBMIT_HANDLER = _REPO_ROOT / "extensions/nodes/align-words-submit/1.0.0/src/handler.py"
_COLLECT_HANDLER = _REPO_ROOT / "extensions/nodes/transcribe-speech/1.0.0/src/handler.py"
_PLAN_HANDLER = _REPO_ROOT / "extensions/nodes/align-window-plan/1.0.0/src/handler.py"


def _literal_constant(path: Path, name: str) -> float:
    """Read a module-level numeric constant WITHOUT importing the module.

    Same reason as the sibling gate: importing the image needs numpy and importing either node
    needs the middleware layer, and reading the source is what makes this a check on the FILES
    rather than on whatever a fixture injected.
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
                    f"{name} in {path.name} is not a literal — this gate compares "
                    "written-down numbers and cannot evaluate an expression"
                )
                return float(value.value)
    raise AssertionError(f"{name} not found in {path}")


def test_the_three_files_exist_where_this_gate_expects_them():
    """A rename would otherwise make this pass by finding nothing."""
    assert _IMAGE_ALIGN.is_file(), _IMAGE_ALIGN
    assert _SUBMIT_HANDLER.is_file(), _SUBMIT_HANDLER
    assert _COLLECT_HANDLER.is_file(), _COLLECT_HANDLER
    assert _PLAN_HANDLER.is_file(), _PLAN_HANDLER


def test_a_merged_cue_cannot_exceed_the_span_budget():
    cap = _literal_constant(_COLLECT_HANDLER, "DEFAULT_MAX_MERGED_CUE_SECONDS")
    budget = _literal_constant(_SUBMIT_HANDLER, "DEFAULT_SPAN_SECONDS")

    assert 0 < cap <= budget, (
        f"transcribe-speech may emit a cue of {cap:.0f}s while align-words-submit plans "
        f"{budget:.0f}s spans and can only cut at cue boundaries — the longest cue is a floor "
        "on the longest span, so this lets ASR hand the aligner something it cannot split"
    )


def test_a_merged_cue_cannot_exceed_the_windowed_planners_span_budget():
    """align-window-plan plans the same spans as align-words-submit, so the same bound holds."""
    cap = _literal_constant(_COLLECT_HANDLER, "DEFAULT_MAX_MERGED_CUE_SECONDS")
    budget = _literal_constant(_PLAN_HANDLER, "DEFAULT_SPAN_SECONDS")
    min_span = _literal_constant(_PLAN_HANDLER, "MIN_SPAN_SECONDS")

    assert 0 < cap <= budget, (
        f"transcribe-speech may emit a cue of {cap:.0f}s while align-window-plan plans "
        f"{budget:.0f}s spans and can only cut at cue boundaries"
    )
    assert min_span == _literal_constant(_SUBMIT_HANDLER, "MIN_SPAN_SECONDS")


def test_a_merged_cue_cannot_exceed_the_images_per_pass_ceiling():
    cap = _literal_constant(_COLLECT_HANDLER, "DEFAULT_MAX_MERGED_CUE_SECONDS")
    ceiling = _literal_constant(_IMAGE_ALIGN, "MAX_ALIGN_SECONDS_PER_PASS")

    assert 0 < cap <= ceiling, (
        f"transcribe-speech may emit a cue of {cap:.0f}s against the alignment image's "
        f"{ceiling:.0f}s per-pass ceiling. An unsplittable cue over the ceiling fails the run "
        "at the alignment wait, after all of the ASR work has already been paid for"
    )
