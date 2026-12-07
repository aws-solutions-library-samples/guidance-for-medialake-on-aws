#!/usr/bin/env python3
"""Generate the onnx-audio-inference voice test clip and its fbank reference.

The clip is synthetic, speech-like audio: a glottal pulse train with a slow
pitch contour, shaped by three formant resonators and gated into syllables,
plus a little seeded noise. It is not a recording of anyone, so it needs no
licence or consent. Output is 1.000 s, 16 kHz, mono, 16-bit PCM (16000
frames), the shape the image's tests and its build gate expect.

The sample loop uses only IEEE arithmetic (+, -, *, /) and a seeded
``random.Random``; the few transcendental values (resonator coefficients) are
rounded to 12 decimals first. So the bytes are identical on every platform,
and ``scripts/tests/test_voice_fixture.py`` checks the committed clip against
a fresh run.

Usage:
  python3 scripts/make-voice-fixture.py                 # write the clip to all versions
  python3 scripts/make-voice-fixture.py --out x.wav     # write it elsewhere (repeatable)
  uv run --python 3.13 --with numpy --with torch --with torchaudio \\
      python scripts/make-voice-fixture.py --reference  # regenerate wespeaker_reference.npz

``--reference`` computes ``torchaudio.compliance.kaldi.fbank`` on the committed
clip with the WeSpeaker front-end parameters and writes ``fbank`` and
``fbank_cmn`` (float32) next to it in every version. ``--check-parameters``
only checks that the same call reproduces the committed reference for the
committed clip, so a parameter drift is caught before regenerating.
"""

from __future__ import annotations

import argparse
import math
import pathlib
import random
import struct
import sys
import wave

REPO = pathlib.Path(__file__).resolve().parent.parent
IMAGE = REPO / "extensions" / "images" / "onnx-audio-inference"
VERSIONS = ("1.0.0",)
CLIP = "voice_1s_16k_mono.wav"
REFERENCE = "wespeaker_reference.npz"

RATE = 16000
FRAMES = 16000
SEED = 20261127
PEAK = 0.65  # about -3.7 dBFS

# (centre Hz, bandwidth Hz) per syllable: a rough /a/, /i/, /u/, /e/, /o/.
VOWELS = (
    ((730, 90), (1090, 110), (2440, 160)),
    ((270, 60), (2290, 120), (3010, 180)),
    ((300, 70), (870, 90), (2240, 150)),
    ((530, 80), (1840, 120), (2480, 160)),
    ((570, 80), (840, 100), (2410, 160)),
)
# (start, end) frame of each syllable; the gaps are short pauses.
SYLLABLES = ((400, 3200), (3800, 6600), (7000, 9600), (10200, 12900), (13300, 15700))


def _fixed(x: float) -> float:
    """Round a libm result so a last-bit difference between platforms vanishes."""
    return round(x, 12)


def _resonator(freq: float, bw: float) -> tuple[float, float, float]:
    r = _fixed(math.exp(-math.pi * bw / RATE))
    c = _fixed(math.cos(2.0 * math.pi * freq / RATE))
    a1 = 2.0 * r * c
    a2 = -(r * r)
    gain = 1.0 - a1 - a2
    return gain, a1, a2


def _pitch(n: int) -> float:
    """Fundamental in Hz: a rise-fall contour from 120 to 180 Hz and back."""
    t = n / FRAMES
    if t < 0.4:
        return 120.0 + 150.0 * t
    if t < 0.7:
        return 180.0 - 100.0 * (t - 0.4)
    return 150.0 - 60.0 * (t - 0.7)


def _envelope(n: int, start: int, end: int) -> float:
    """Raised parabola over the syllable: zero at both ends, one in the middle."""
    x = (n - start) / (end - start)
    return 4.0 * x * (1.0 - x)


def synthesise() -> list[int]:
    rng = random.Random(SEED)
    out = [0.0] * FRAMES
    phase = 0.0
    for index, (start, end) in enumerate(SYLLABLES):
        filters = [_resonator(f, b) for f, b in VOWELS[index % len(VOWELS)]]
        state = [[0.0, 0.0] for _ in filters]
        for n in range(start, end):
            phase += _pitch(n) / RATE
            if phase >= 1.0:
                phase -= 1.0
            # Glottal pulse: a short asymmetric bump at the start of each period.
            source = phase * (1.0 - phase / 0.4) * 10.0 if phase < 0.4 else 0.0
            source += (rng.random() - 0.5) * 0.08
            y = 0.0
            for k, (gain, a1, a2) in enumerate(filters):
                s = state[k]
                v = gain * source + a1 * s[0] + a2 * s[1]
                s[1] = s[0]
                s[0] = v
                y += v
            out[n] = y * _envelope(n, start, end)
    top = max(abs(v) for v in out)
    scale = PEAK * 32767.0 / top
    # A floor of noise and a quiet 40 Hz triangle hum everywhere (in sample
    # units, after scaling), so no fbank band is ever empty, even in the
    # pauses: pre-emphasis leaves white noise almost nothing in the lowest bands.
    samples = []
    for n, v in enumerate(out):
        x = (n * 40 % RATE) / RATE
        hum = (4.0 * x - 1.0 if x < 0.5 else 3.0 - 4.0 * x) * 600.0
        floor = (rng.random() - 0.5) * 1000.0
        samples.append(max(-32768, min(32767, int(round(v * scale + hum + floor)))))
    return samples


def write_clip(path: pathlib.Path, samples: list[int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def write_reference(clip: pathlib.Path, out: pathlib.Path) -> None:
    import numpy as np
    import torch
    import torchaudio

    def fbank_of(path: pathlib.Path):
        with wave.open(str(path), "rb") as handle:
            raw = handle.readframes(handle.getnframes())
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        feats = torchaudio.compliance.kaldi.fbank(
            torch.from_numpy(samples).unsqueeze(0),
            num_mel_bins=80,
            frame_length=25,
            frame_shift=10,
            dither=0.0,
            energy_floor=0.0,
            window_type="hamming",
            sample_frequency=RATE,
        ).numpy()
        return feats.astype(np.float32)

    feats = fbank_of(clip)
    np.savez(
        out, fbank=feats, fbank_cmn=(feats - feats.mean(axis=0)).astype(np.float32)
    )
    print(
        f"wrote {out} (torch {torch.__version__}, torchaudio {torchaudio.__version__})"
    )


def check_parameters(clip: pathlib.Path, reference: pathlib.Path) -> None:
    """Refuse to regenerate unless the call reproduces a committed pair."""
    import numpy as np

    tmp = reference.with_suffix(".check.npz")
    try:
        write_reference(clip, tmp)
        with np.load(tmp) as fresh, np.load(reference) as committed:
            diff = float(np.abs(fresh["fbank"] - committed["fbank"]).max())
    finally:
        tmp.unlink(missing_ok=True)
    if diff >= 1e-4:
        sys.exit(
            f"torchaudio call does not reproduce {reference} (max diff {diff}); not writing"
        )
    print(f"parameters reproduce {reference} (max diff {diff:.2e})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--out", action="append", type=pathlib.Path, help="write the clip here"
    )
    parser.add_argument(
        "--reference", action="store_true", help="regenerate wespeaker_reference.npz"
    )
    parser.add_argument(
        "--check-parameters",
        action="store_true",
        help="only check the torchaudio call against the committed clip and reference",
    )
    args = parser.parse_args(argv)
    dirs = [IMAGE / v / "tests" / "fixtures" for v in VERSIONS]
    if args.check_parameters:
        check_parameters(dirs[0] / CLIP, dirs[0] / REFERENCE)
        return 0
    if args.reference:
        for d in dirs:
            write_reference(d / CLIP, d / REFERENCE)
        return 0
    samples = synthesise()
    for path in args.out or [d / CLIP for d in dirs]:
        write_clip(path, samples)
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
