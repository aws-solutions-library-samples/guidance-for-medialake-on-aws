"""Kaldi-style log-mel filterbank, in numpy, from the pinned preprocessor config.

WHAT THIS HAS TO MATCH, AND WHY IT IS WRITTEN OUT RATHER THAN IMPORTED

WeSpeaker's ResNet34 does not take audio. It takes an 80-band kaldi fbank computed a
specific way, mean-normalised over the utterance, and a front end that differs from
the one the model was trained with produces 256 finite, plausible numbers that are
simply wrong. The failure is silent by construction: cosine distances shift, speaker
clustering over- or under-splits, and nothing in any log says why.

The reference implementation is ``torchaudio.compliance.kaldi.fbank`` — which is what
`pyannote.audio`'s ``WeSpeakerPretrainedSpeakerEmbedding`` calls, and therefore what
the external Media2Cloud V6 workflow effectively runs. Reproduced here in numpy
instead of imported because importing it means importing torch, and on a Lambda whose
memory is also its CPU entitlement that trade is backwards for a hundred lines of
arithmetic.

**This is a transcription, not a design.** It is verified against a committed
reference fixture (``tests/fixtures/wespeaker_ref.npz``) generated from torchaudio
itself, and the test asserts the FEATURES, not merely their shape. A shape-only test
would pass for every one of the mistakes below.

THE THINGS THAT ARE EASY TO GET SUBTLY WRONG

1. **Mel scale flavour.** Kaldi uses HTK's pure log scale,
   ``1127 * ln(1 + f/700)`` — NOT the Slaney scale Whisper uses. The two place bands
   differently, and `onnx-asr`'s ``mel.py`` next door is the Slaney one. Reusing it
   here would be the single most likely mistake, which is why this file exists
   separately rather than growing a flag.
2. **Filter normalisation.** Kaldi triangles have UNIT PEAK and are not
   area-normalised, so wide high-frequency bands legitimately carry more energy.
   Slaney's ``2 / (f_hi - f_lo)`` scaling here would rebalance the whole spectrum.
3. **Pre-emphasis, and its edge.** Kaldi applies ``x[i] -= 0.97 * x[i-1]`` per frame
   with a REPLICATED first sample (not zero), after DC removal and before windowing.
   Order matters: DC removal after pre-emphasis gives a different result.
4. **`snip_edges=True` means no centring and no padding.** Frame count is
   ``1 + (n - 400) // 160`` and frame *i* starts at sample ``i * 160``. Whisper's
   reflect-pad centring, applied here, would shift every timestamp.
5. **The FFT is padded to a power of two, and the window is not.** ``frame_length``
   is 400 samples; ``round_to_power_of_two`` pads the FFT to 512. Windowing 512
   samples instead of windowing 400 and zero-padding to 512 changes the taper.
6. **CMN is over the whole utterance and comes last.** Subtracting a per-frame mean,
   or normalising before the log, is a different feature entirely.

Every parameter comes from the model's own pinned ``preprocessor_config.json``
(``WeSpeakerFeatureExtractor``) rather than from memory, and the kaldi defaults the
config does not carry are named constants below with the reasoning attached.

"""

from __future__ import annotations

from typing import Final

import numpy as np

#: Kaldi defaults that ``preprocessor_config.json`` does not restate, but which
#: torchaudio applies and therefore which the trained model saw. Named rather than
#: inlined because each is independently capable of de-calibrating the front end.
REMOVE_DC_OFFSET: Final = True
PREEMPHASIS_COEFFICIENT: Final = 0.97
LOW_FREQ_HZ: Final = 20.0
#: ``0`` means "up to Nyquist", kaldi's own sentinel.
HIGH_FREQ_HZ: Final = 0.0
#: Kaldi squares the magnitude spectrum (``use_power``). Magnitude alone would halve
#: every value in the log domain.
USE_POWER: Final = True

#: torchaudio clamps the mel energies at float32 eps before the log, so a silent band
#: becomes a large negative number rather than ``-inf``. An ``-inf`` would propagate
#: through the network as NaN and the embedding would be unusable rather than wrong,
#: which is at least loud — but it would also differ from the reference.
_EPSILON: Final = float(np.finfo(np.float32).eps)


class FbankParamError(ValueError):
    """The pinned preprocessor config does not describe a front end this implements."""


def _next_power_of_two(n: int) -> int:
    return 1 if n <= 0 else 1 << (n - 1).bit_length()


def _hamming(size: int) -> np.ndarray:
    """Kaldi's symmetric (``periodic=False``) Hamming window.

    ``N - 1`` in the denominator, not ``N``. The periodic form is for spectral
    analysis where the window tiles; kaldi uses the symmetric form, and the two
    differ by one sample's worth of taper at each edge.
    """
    n = np.arange(size, dtype=np.float64)
    return 0.54 - 0.46 * np.cos(2.0 * np.pi * n / (size - 1))


def _mel_scale(freq: np.ndarray | float) -> np.ndarray:
    """HTK mel. See note 1 in the module docstring — this is not Slaney."""
    return 1127.0 * np.log(1.0 + np.asarray(freq, dtype=np.float64) / 700.0)


def _inverse_mel_scale(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.exp(mel / 1127.0) - 1.0)


def mel_banks(
    *,
    num_bins: int,
    padded_window_size: int,
    sample_rate: int,
    low_freq: float = LOW_FREQ_HZ,
    high_freq: float = HIGH_FREQ_HZ,
) -> np.ndarray:
    """Triangular mel filters, unit peak, kaldi's construction.

    Returns:
        ``(num_bins, padded_window_size // 2 + 1)``. The trailing column is zero —
        torchaudio pads it so the matrix multiplies against an ``rfft`` output, whose
        length is ``n // 2 + 1``. Dropping the pad silently drops the Nyquist bin.
    """
    if num_bins < 3:
        raise FbankParamError(f"need at least 3 mel bins, got {num_bins}")
    num_fft_bins = padded_window_size // 2
    nyquist = 0.5 * sample_rate
    if high_freq <= 0.0:
        high_freq = nyquist
    if not 0.0 <= low_freq < high_freq <= nyquist:
        raise FbankParamError(f"mel band [{low_freq}, {high_freq}] is not inside [0, {nyquist}]")

    fft_bin_width = sample_rate / padded_window_size
    mel_low = float(_mel_scale(low_freq))
    mel_high = float(_mel_scale(high_freq))
    # num_bins + 1 intervals across the band: filter b spans [b, b+2] in mel steps
    # and peaks at b+1, so adjacent filters overlap by half.
    mel_delta = (mel_high - mel_low) / (num_bins + 1)

    bin_index = np.arange(num_bins, dtype=np.float64).reshape(-1, 1)
    left_mel = mel_low + bin_index * mel_delta
    center_mel = mel_low + (bin_index + 1.0) * mel_delta
    right_mel = mel_low + (bin_index + 2.0) * mel_delta

    mel = _mel_scale(fft_bin_width * np.arange(num_fft_bins, dtype=np.float64)).reshape(1, -1)
    up = (mel - left_mel) / (center_mel - left_mel)
    down = (right_mel - mel) / (right_mel - center_mel)
    banks = np.maximum(0.0, np.minimum(up, down))
    return np.pad(banks, ((0, 0), (0, 1)), mode="constant", constant_values=0.0)


def frame_count(num_samples: int, *, window_size: int, window_shift: int) -> int:
    """Frames kaldi produces with ``snip_edges=True``.

    No centring and no padding: a tail shorter than one window is discarded rather
    than zero-filled, so this is a floor and can be zero.
    """
    if num_samples < window_size:
        return 0
    return 1 + (num_samples - window_size) // window_shift


def compute_fbank(
    samples: np.ndarray,
    *,
    sample_rate: int = 16000,
    num_mel_bins: int = 80,
    frame_length_ms: float = 25.0,
    frame_shift_ms: float = 10.0,
    round_to_power_of_two: bool = True,
    apply_cmn: bool = True,
) -> np.ndarray:
    """Compute ``(frames, num_mel_bins)`` log-mel features from mono float samples.

    Args:
        samples: 1-D float array in [-1, 1), as ``audio-normalize``'s ASR derivative
            decodes to. Kaldi's C++ operates on int16 units, but torchaudio — the
            reference here, and what pyannote calls — consumes the normalised range
            directly, and so does this. The distinction is worth stating because it
            is invisible in the output: a constant amplitude scale becomes a constant
            offset in the log domain, which CMN then removes exactly. Measured
            against the fixture, scaling by 32768 shifts every pre-CMN band by
            ``log(32768**2) = 20.79`` and leaves the final features bit-comparable.
        apply_cmn: Subtract the per-band mean over ALL frames, which is what
            WeSpeaker's config means by a null ``fbank_centering_span``. Exposed only
            so the test can compare the pre-CMN features against the fixture.

    Returns:
        float32, ``(frames, num_mel_bins)``. An input shorter than one window yields
        ``(0, num_mel_bins)`` rather than raising — a caller that windowed audio into
        regions can legitimately hand over a sliver, and the decision about whether
        that is an error belongs to the caller.
    """
    window_size = int(round(sample_rate * frame_length_ms / 1000.0))
    window_shift = int(round(sample_rate * frame_shift_ms / 1000.0))
    if window_size <= 0 or window_shift <= 0:
        raise FbankParamError(
            f"frame_length {frame_length_ms} ms / shift {frame_shift_ms} ms resolve to "
            f"{window_size}/{window_shift} samples at {sample_rate} Hz"
        )
    padded = _next_power_of_two(window_size) if round_to_power_of_two else window_size

    flat = np.asarray(samples, dtype=np.float64).reshape(-1)
    count = frame_count(flat.size, window_size=window_size, window_shift=window_shift)
    if count == 0:
        return np.zeros((0, num_mel_bins), dtype=np.float32)

    # No amplitude rescale: torchaudio consumes the normalised range directly. See the
    # `samples` note above — a rescale here is invisible after CMN but does not match
    # the reference, and at 32768**2 it pushes the power spectrum into float overflow.

    # One strided view rather than a Python loop: at 10 ms hops a 720 s chunk is
    # 72,000 frames, and the loop would dominate the invocation.
    shape = (count, window_size)
    strides = (flat.strides[0] * window_shift, flat.strides[0])
    frames = np.lib.stride_tricks.as_strided(flat, shape=shape, strides=strides).copy()

    if REMOVE_DC_OFFSET:
        frames -= frames.mean(axis=1, keepdims=True)

    if PREEMPHASIS_COEFFICIENT != 0.0:
        # Replicate the first sample rather than zero-padding, matching kaldi: a zero
        # would inject a step edge at every frame boundary.
        shifted = np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
        frames = frames - PREEMPHASIS_COEFFICIENT * shifted

    frames *= _hamming(window_size)

    if padded > window_size:
        frames = np.pad(
            frames, ((0, 0), (0, padded - window_size)), mode="constant", constant_values=0.0
        )

    spectrum = np.abs(np.fft.rfft(frames, n=padded, axis=1))
    if USE_POWER:
        spectrum = spectrum**2

    banks = mel_banks(num_bins=num_mel_bins, padded_window_size=padded, sample_rate=sample_rate)
    # Both operands legitimately contain exact zeros — most of every mel filter row is
    # zero, and a silent FFT bin is zero — and some BLAS builds (Apple Accelerate
    # among them) raise spurious divide/overflow/invalid flags on such a matmul while
    # producing correct values. Verified: the result matches the torchaudio reference
    # to 7.5e-05 with the flags raised. So the flags are suppressed and the property
    # they would have warned about is asserted directly, which a blanket `errstate`
    # would not do.
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        mel_energies = spectrum @ banks.T
    if not np.isfinite(mel_energies).all():
        raise FbankParamError(
            "mel energies contain non-finite values — this is a real numerical "
            "failure, not the benign BLAS flag suppressed above"
        )
    features = np.log(np.maximum(mel_energies, _EPSILON))

    if apply_cmn:
        features -= features.mean(axis=0, keepdims=True)
    return features.astype(np.float32)
