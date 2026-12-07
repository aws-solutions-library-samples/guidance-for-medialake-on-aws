"""The committed onnx-audio-inference voice clip is what scripts/make-voice-fixture.py writes.

The clip replaced a recording of unknown provenance; this pins that the committed bytes
come from the generator, in every image version, and keep the shape the image tests and
its build gate read.
"""

from __future__ import annotations

import importlib.util
import sys
import wave
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "make_voice_fixture", SCRIPTS / "make-voice-fixture.py"
)
assert _spec is not None and _spec.loader is not None
mvf = importlib.util.module_from_spec(_spec)
sys.modules["make_voice_fixture"] = mvf
_spec.loader.exec_module(mvf)

COMMITTED = [mvf.IMAGE / v / "tests" / "fixtures" / mvf.CLIP for v in mvf.VERSIONS]


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("voice") / mvf.CLIP
    mvf.main(["--out", str(out)])
    return out


@pytest.mark.parametrize("committed", COMMITTED, ids=[c.parts[-4] for c in COMMITTED])
def test_the_committed_clip_is_the_generated_one(
    generated: Path, committed: Path
) -> None:
    assert committed.read_bytes() == generated.read_bytes()


def test_the_clip_has_the_shape_the_image_reads(generated: Path) -> None:
    with wave.open(str(generated), "rb") as handle:
        assert handle.getframerate() == 16000
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getnframes() == 16000
    assert generated.stat().st_size == 32044


def test_it_is_not_clipped_or_silent(generated: Path) -> None:
    with wave.open(str(generated), "rb") as handle:
        raw = handle.readframes(handle.getnframes())
    samples = [
        int.from_bytes(raw[i : i + 2], "little", signed=True)
        for i in range(0, len(raw), 2)
    ]
    peak = max(abs(s) for s in samples)
    assert 0.5 * 32767 < peak < 0.71 * 32767  # about -3 dBFS, never full scale
    assert (
        max(abs(s) for s in samples[:400]) > 0
    )  # the noise floor reaches the first frame
