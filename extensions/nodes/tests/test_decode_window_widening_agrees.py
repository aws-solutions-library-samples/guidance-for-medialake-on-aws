"""``windows.py`` exists twice — the whole-asset path and the per-window path must agree.

``transcribe-speech-submit`` widens the segmenter's regions into decodable spans, and
``transcribe-window`` has to do the identical widening to its SUBSET of those regions.
Neither can import the other: a node is packaged as its own Lambda zip from its own ``src/``
directory, so there is no shared module to import and the file is duplicated.

**Why a drift here is invisible rather than loud.** Both copies produce spans the model
happily decodes; they just produce DIFFERENT ones. A pipeline that fans out over windows
would return a transcript subtly unlike the single-shot path — a few cues shifted, a short
region either padded or looping — and every stage downstream would report success. The three
constants are also individually load-bearing and measured: the pad was tested as a suspected
bug and kept (removing it took the sentence count from 21 to 10), and the 5-second floor
exists because Whisper repeats rather than returning nothing on a fragment (one short region
produced ninety-odd repetitions of "Okay.").

So this compares the two files BYTE FOR BYTE, not just their constants. Anything less would
let the merging or padding arithmetic diverge while the numbers still matched, which is the
half of the module that actually decides where cues land.

"""

from __future__ import annotations

from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent

_WHOLE_ASSET = _NODES_ROOT / "transcribe-speech-submit/1.0.0/src/windows.py"
_PER_WINDOW = _NODES_ROOT / "transcribe-window/1.0.0/src/windows.py"


def test_both_copies_exist() -> None:
    """Guard the paths — a rename would otherwise make every assertion below vacuous."""
    assert _WHOLE_ASSET.is_file(), f"missing {_WHOLE_ASSET}"
    assert _PER_WINDOW.is_file(), f"missing {_PER_WINDOW}"


def test_the_two_copies_are_identical() -> None:
    whole = _WHOLE_ASSET.read_text(encoding="utf-8")
    window = _PER_WINDOW.read_text(encoding="utf-8")
    assert whole == window, (
        "transcribe-speech-submit and transcribe-window carry different copies of "
        "windows.py. The per-window path would then widen its regions differently from the "
        "whole-asset path, producing a transcript that is subtly unlike the single-shot one "
        "while every stage still reports success. Copy the file rather than editing one "
        "side, or move it into the node-middleware layer and import it in both."
    )


def test_the_measured_constants_are_the_measured_values() -> None:
    """A second, narrower assertion so a failure says WHICH number moved.

    The byte comparison above catches everything, but its message cannot tell you that the
    pad went from 0.5 to 0 — and that is the change most likely to be made on purpose, by
    someone who has not read why it is there.
    """
    import ast

    tree = ast.parse(_WHOLE_ASSET.read_text(encoding="utf-8"))
    found: dict[str, float] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float)):
                found[node.target.id] = float(node.value.value)

    assert found.get("DEFAULT_MERGE_GAP_SECONDS") == 2.0
    assert found.get("DEFAULT_MIN_WINDOW_SECONDS") == 5.0, (
        "the 5-second floor is why a fragment does not make the decoder loop; a 1.0s region "
        "padded to 5s returned 60 cues and the same region padded to 15s returned 138"
    )
    assert found.get("DEFAULT_PAD_SECONDS") == 0.5, (
        "the 0.5s pad is load-bearing and measured — making it conditional took the "
        "sentence count from 21/21/17 across three runs to 10/10"
    )
