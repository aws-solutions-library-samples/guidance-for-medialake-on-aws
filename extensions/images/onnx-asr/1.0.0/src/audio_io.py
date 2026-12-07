"""Read the 16 kHz mono PCM WAV that ``audio-normalize`` produces.

WHY THE STANDARD LIBRARY IS ENOUGH, AND WHY THAT IS A CONSTRAINT NOT A SHORTCUT

The pipeline's ``audio-normalize`` node emits an ``asr_derivative`` at exactly 16 kHz
mono 16-bit PCM (``ASR_SAMPLE_RATE = 16000``, ``ASR_CHANNELS = 1``), transcoded by
ffmpeg from the local analysis master. That is Whisper's native input format, so this
module's job is to read it and nothing else — no resampling, no channel mixing, no
format sniffing.

It therefore REFUSES anything else rather than converting it. A reader that quietly
resampled would move a decode decision out of the node that owns decoding and into
per-region code that runs many times per asset, and it would do it with whatever
resampler happened to be available. 44100 to 16000 is not an integer ratio; a
stride-based decimation aliases badly enough to cost word error rate, and it would do
so silently — the transcript would simply be worse, with nothing in the output saying
why. Refusing names the real problem (the caller passed the wrong representation)
instead of hiding it as quality loss.

"""

from __future__ import annotations

import wave
from typing import Final

import numpy as np

#: Whisper's input rate. Not configurable: the mel front end's window and hop are
#: expressed in samples and the model's 30-second receptive field is 480,000 samples,
#: so a different rate is a different model.
SAMPLE_RATE: Final = 16000

#: 16-bit signed PCM, which is what `audio-normalize` writes and what the scaling
#: below assumes.
SAMPLE_WIDTH_BYTES: Final = 2

_INT16_FULL_SCALE: Final = 32768.0


class AudioFormatError(ValueError):
    """The WAV is not the 16 kHz mono PCM the ASR path requires."""


def read_wav_mono16k(path: str) -> np.ndarray:
    """Decode a 16 kHz mono 16-bit PCM WAV to float32 in [-1, 1).

    Returns:
        A 1-D float32 array of samples. An empty file yields an empty array rather
        than raising — a region with no audio is a legitimate empty transcript, and
        the caller distinguishes that from a malformed input.

    Raises:
        AudioFormatError: On any rate, channel count or sample width other than the
            one the ASR derivative guarantees, naming what was found. Scaling int16
            as though it were int32, or reading interleaved stereo as mono, produces
            an array that is the right SHAPE and the wrong AUDIO — so this is checked
            rather than assumed.
    """
    with wave.open(path, "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.getnframes()

        if rate != SAMPLE_RATE:
            raise AudioFormatError(
                f"expected {SAMPLE_RATE} Hz, got {rate} Hz. Pass audio-normalize's "
                "asr_derivative (16 kHz mono), not the 44.1 kHz analysis master — this "
                "reader deliberately does not resample."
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
    # the positive maximum would let the most negative sample exceed -1.0. The
    # asymmetry is inaudible but it is also free to get right.
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / _INT16_FULL_SCALE
    return samples


def duration_seconds(samples: np.ndarray) -> float:
    """Wall-clock duration of a sample array at the fixed ASR rate."""
    return float(len(samples)) / SAMPLE_RATE
