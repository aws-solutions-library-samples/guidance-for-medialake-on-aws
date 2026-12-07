"""Read the 16 kHz mono PCM WAV that ``audio-normalize`` produces.

Deliberately the same reader as ``onnx-asr``'s ``audio_io``, and deliberately a copy
rather than a shared module. The two images have no build-time relationship — each
COPYs its own ``src`` from the repo root and the buildspec hashes them independently —
so sharing would mean promoting this into ``onnx-runtime-base``, which is the *image*
layer and currently carries no audio concern at all. Ninety lines duplicated is the
cheaper of the two mistakes; if a third audio image lands, that trade flips and this
should move to the base.

WHY THE STANDARD LIBRARY IS ENOUGH, AND WHY THAT IS A CONSTRAINT NOT A SHORTCUT

``audio-normalize`` emits an ``asr_derivative`` at exactly 16 kHz mono 16-bit PCM,
transcoded by ffmpeg from the local analysis master. 16 kHz is also what BOTH models
this image serves require — ``pyannote/segmentation-3.0``'s convolution offset and
step are expressed in samples, and WeSpeaker's frame length and shift likewise — so a
different rate is a different model rather than a conversion.

So this REFUSES anything else rather than converting it. A reader that quietly
resampled would move a decode decision out of the node that owns decoding into code
that runs many times per asset, with whatever resampler happened to be available.
44100:16000 is not an integer ratio and a stride decimation aliases badly enough to
move both segmentation boundaries and voiceprint distances — silently, since the
output stays well-formed. Refusing names the real problem (the caller passed the wrong
representation) instead of hiding it as quality loss.

"""

from __future__ import annotations

import wave
from typing import Final

import numpy as np

#: Both models' rate. See the module docstring — not a preference.
SAMPLE_RATE: Final = 16000
SAMPLE_WIDTH_BYTES: Final = 2

_INT16_FULL_SCALE: Final = 32768.0


class AudioFormatError(ValueError):
    """The WAV is not the 16 kHz mono PCM these models require."""


def read_wav_mono16k(path: str) -> np.ndarray:
    """Decode a 16 kHz mono 16-bit PCM WAV to float32 in [-1, 1).

    Returns:
        A 1-D float32 array. An empty file yields an empty array rather than raising —
        a region with no audio is a legitimate empty result, and the caller
        distinguishes that from a malformed input.

    Raises:
        AudioFormatError: On any rate, channel count or sample width other than the
            one the ASR derivative guarantees, naming what was found. Scaling int16 as
            though it were int32, or reading interleaved stereo as mono, produces an
            array of the right SHAPE and the wrong AUDIO — so this is checked rather
            than assumed.
    """
    with wave.open(path, "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.getnframes()

        if rate != SAMPLE_RATE:
            raise AudioFormatError(
                f"expected {SAMPLE_RATE} Hz, got {rate} Hz. Pass audio-normalize's "
                "asr_derivative (16 kHz mono), not the analysis master — this reader "
                "deliberately does not resample."
            )
        if channels != 1:
            raise AudioFormatError(
                f"expected mono, got {channels} channels. Pass audio-normalize's "
                "asr_derivative, which is already mono."
            )
        if width != SAMPLE_WIDTH_BYTES:
            raise AudioFormatError(
                f"expected {SAMPLE_WIDTH_BYTES}-byte (16-bit) samples, got {width}."
            )

        raw = handle.readframes(frames)

    if not raw:
        return np.zeros(0, dtype=np.float32)

    # `/ 32768.0` rather than `/ 32767.0`: int16 spans -32768..32767, so dividing by
    # the positive maximum would let the most negative sample exceed -1.0.
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / _INT16_FULL_SCALE


def slice_seconds(samples: np.ndarray, start_sec: float, end_sec: float) -> np.ndarray:
    """Clamped slice in seconds, for extracting a speech region's audio.

    Clamps rather than raising: a region derived from frame indices can round a
    hair past the end of the array, and failing an entire chunk over a rounding
    artefact at its final frame would be worse than returning the samples that exist.
    """
    if end_sec <= start_sec:
        return np.zeros(0, dtype=np.float32)
    lo = max(0, int(round(start_sec * SAMPLE_RATE)))
    hi = min(samples.size, int(round(end_sec * SAMPLE_RATE)))
    if hi <= lo:
        return np.zeros(0, dtype=np.float32)
    return samples[lo:hi]


def duration_seconds(samples: np.ndarray) -> float:
    """Wall-clock duration of a sample array at the fixed rate."""
    return float(samples.size) / SAMPLE_RATE
