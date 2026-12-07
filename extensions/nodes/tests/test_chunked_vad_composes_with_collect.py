"""``segment-window`` emits what ``diarize-segment`` folds, and shapes regions the same way.

Two nodes, one contract, and nothing inside either can check it. ``segment-window`` publishes a
per-chunk block; ``diarize-segment.fold_chunk_manifest`` reads specific keys out of it. If the
producer renames one, the fold either raises deep in a Map iteration or — worse for
``chunk_start_sec`` — cannot place a chunk at all, and the run reports success with every
chunk's regions stacked at the top of the asset.

``segmentation.py`` is also duplicated between the two nodes. It carries the vad_cfg floors that
decide what counts as speech, and m2cv6 applies those floors PER CHUNK, inside its VAD Lambda —
so a chunked run and an unchunked run of the same asset must apply the identical arithmetic or
they disagree about the audio while both report success.

"""

from __future__ import annotations

import ast
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent

_PRODUCER = _NODES_ROOT / "segment-window/1.0.0/src/handler.py"
_COLLECTOR = _NODES_ROOT / "diarize-segment/1.0.0/src/handler.py"
_SHAPING_PRODUCER = _NODES_ROOT / "segment-window/1.0.0/src/segmentation.py"
_SHAPING_COLLECTOR = _NODES_ROOT / "diarize-segment/1.0.0/src/segmentation.py"

#: The keys `fold_chunk_manifest` reads off each chunk's `data` block.
#:
#: `chunk_start_sec` is the one whose absence is silent rather than loud in the worst way: the
#: fold refuses when it is missing, but a fold that ever defaulted it would stack every chunk
#: at zero and still succeed.
#:
#: `frame_duration_sec` is here for the same reason and was added late: the fold used to take
#: `config.frameDurationSec or 0.016875` and ignore what every chunk reported, which is exactly
#: the local defaulting the single-job path refuses ("deriving it here would place every region
#: at the wrong time without raising"). It now reads the model's own value and refuses when no
#: chunk carried one, so `segment-window` must keep emitting it.
_FOLD_READS = (
    "chunk_start_sec",
    "speech_regions",
    "overlap_regions",
    "audio_duration_sec",
    "frame_duration_sec",
)

#: Constants both submit paths must agree on, because they address the same model.
#:
#: The model id is a STRING the Models Service resolves at runtime, so a wrong one is not a
#: type error or an import error — it is `Model reference 'internal/...' not found`, raised
#: once per Map iteration, minutes into a run, after the audio has already been normalised.
#: Written from memory as `pyannote-segmentation-3.0-onnx` when the catalog names it
#: `pyannote-segmentation-3-0-onnx`, which nothing local could catch.
_SUBMIT_CONSTANTS = ("SEGMENT_MODE", "SEGMENT_MODEL_ID")

_SUBMIT_A = _NODES_ROOT / "segment-window/1.0.0/src/handler.py"
_SUBMIT_B = _NODES_ROOT / "diarize-segment-submit/1.0.0/src/handler.py"


def test_both_files_exist() -> None:
    for path in (_PRODUCER, _COLLECTOR, _SHAPING_PRODUCER, _SHAPING_COLLECTOR):
        assert path.is_file(), f"missing {path}"


def _emitted_keys(path: Path) -> set[str]:
    """The literal string keys of every dict the module builds — a superset of its output."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)
    return keys


def test_the_producer_emits_every_key_the_fold_reads() -> None:
    emitted = _emitted_keys(_PRODUCER)
    missing = [key for key in _FOLD_READS if key not in emitted]
    assert not missing, (
        f"segment-window does not emit {missing}, which diarize-segment.fold_chunk_manifest "
        "reads off every chunk. A missing chunk_start_sec is refused by the fold; anything "
        "that ever defaulted it would place every chunk at the top of the asset and report "
        "success."
    )


def test_the_fold_reads_the_keys_this_test_claims_it_does() -> None:
    """Keeps the list above honest — otherwise it can rot into asserting nothing.

    A test that pins a producer against a hardcoded list of keys is only as good as the list.
    This re-derives it from the collector's source, so a key removed from the fold and left
    here shows up as a failure in this file rather than as false confidence.
    """
    source = _COLLECTOR.read_text(encoding="utf-8")
    fold = source[source.index("def fold_chunk_manifest(") :]
    fold = fold[: fold.index("\ndef ", 1)]
    for key in _FOLD_READS:
        assert f'"{key}"' in fold, (
            f"_FOLD_READS names {key!r} but fold_chunk_manifest no longer mentions it. Update "
            "the list, or the producer assertion above is checking a contract that has moved."
        )


def test_the_shaping_copies_are_identical() -> None:
    producer = _SHAPING_PRODUCER.read_text(encoding="utf-8")
    collector = _SHAPING_COLLECTOR.read_text(encoding="utf-8")
    assert producer == collector, (
        "segment-window and diarize-segment carry different copies of segmentation.py. The "
        "vad_cfg floors decide what counts as speech and m2cv6 applies them per chunk, so a "
        "drift means a chunked run and an unchunked run of the same asset disagree about the "
        "audio while both report success. Copy the file rather than editing one side."
    )


def test_the_producer_does_not_rebase_its_regions() -> None:
    """Chunk-local plus an offset, never absolute — the offset is the IMAGE's, not the plan's.

    The image crops to a sample boundary, so the second it cropped at and the second the plan
    asked for differ by up to one sample. A producer that added its own offset would drift by
    that much per chunk, and the fold adding the published offset on top would double-apply.
    """
    source = _PRODUCER.read_text(encoding="utf-8")
    body = source[source.index("def handler(") :]
    assert "r.start +" not in body, (
        "segment-window appears to add an offset to its region starts. Regions must stay "
        "chunk-local: diarize-segment.merge_chunk_regions applies chunk_start_sec, so doing "
        "it here too double-applies it and relocates every region by a whole chunk."
    )
    assert '"chunk_start_sec": float(chunk_start)' in body, (
        "segment-window must publish the offset it did NOT apply, and publish the one the "
        "image reported. Anything derived from the requested window start drifts by up to a "
        "sample per chunk with no way to notice."
    )


def _string_constant(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
        if target == name and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                return node.value.value
    raise AssertionError(f"{name} not found as a string constant in {path}")


def test_both_submit_paths_address_the_same_model() -> None:
    """The chunked and whole-asset submits must name one model, spelled one way.

    This is not a hypothetical. `segment-window` was written with
    ``pyannote-segmentation-3.0-onnx`` where the catalog registers
    ``pyannote-segmentation-3-0-onnx``. Nothing local could catch it: the id is a string the
    Models Service resolves at runtime, so the failure was ``Model reference 'internal/...'
    not found`` raised once per Map iteration, several minutes into a live 61-minute run,
    after the audio had already been normalised and the chunks planned.

    Comparing the two nodes rather than pinning a literal is what keeps this honest — a
    re-pin to a new checkpoint should move both sides together, and this fails if it moves one.
    """
    for name in _SUBMIT_CONSTANTS:
        chunked = _string_constant(_SUBMIT_A, name)
        whole = _string_constant(_SUBMIT_B, name)
        assert chunked == whole, (
            f"{name} differs between the chunked and whole-asset segmentation submits: "
            f"segment-window={chunked!r}, diarize-segment-submit={whole!r}. They address the "
            "same model, and the Models Service resolves the id at runtime — so a mismatch "
            "is not caught until a live run fails per Map iteration."
        )


def test_the_model_id_uses_no_dots() -> None:
    """A narrower assertion, because the two-node comparison passes if BOTH are wrong.

    The catalog spells the checkpoint's version with hyphens (``3-0``). A dotted id reads
    perfectly and resolves to nothing.
    """
    model_id = _string_constant(_SUBMIT_A, "SEGMENT_MODEL_ID")
    assert "." not in model_id, (
        f"SEGMENT_MODEL_ID is {model_id!r}. The catalog spells the version with hyphens, so a "
        "dotted id resolves to nothing at runtime while reading as correct here."
    )
