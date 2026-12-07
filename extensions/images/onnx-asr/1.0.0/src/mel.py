"""Whisper's log-mel front end, in numpy, from the pinned preprocessor config.

WHAT THIS HAS TO MATCH, AND WHY IT IS WRITTEN OUT RATHER THAN IMPORTED

Whisper's encoder does not take audio. It takes an 80-band log-mel spectrogram
computed a specific way, and a front end that differs from the one the model was
trained with degrades transcription without erroring — the model happily consumes a
wrong-but-well-shaped array. So every constant here comes from the PINNED
``preprocessor_config.json`` rather than from memory, and the pieces the config does
not carry (the mel filterbank's construction, the dynamic-range floor) are written
explicitly with the reasoning attached.

The reference implementation is `transformers`' ``WhisperFeatureExtractor``. Reproduced
here instead of imported because importing it means importing `transformers`, and with
it torch — on a Lambda whose memory is also its CPU entitlement, that trade is
backwards for sixty lines of arithmetic.

THE FOUR THINGS THAT ARE EASY TO GET SUBTLY WRONG

1. **Mel scale flavour.** Whisper uses the SLANEY scale (linear below 1 kHz, log
   above), not HTK's pure log. They differ by a few percent in band placement, which
   is enough to smear formants across bands.
2. **Filter normalisation.** Slaney filters are area-normalised (each triangle scaled
   by ``2 / (f_hi - f_lo)``), so wide high-frequency bands do not dominate narrow low
   ones. Unnormalised triangles give a spectrogram with the right shape and the wrong
   balance.
3. **The reflect pad.** ``np.pad(..., mode="reflect")`` by ``n_fft // 2`` centres each
   frame, which is what makes frame *i* correspond to time ``i * hop / rate``. Without
   it every timestamp is shifted by 12.5 ms and the drift is uniform, so it looks like
   a model that is merely slightly late rather than a bug.
4. **The dynamic-range floor.** ``log10`` is clamped to 8 dB below the maximum and then
   mapped to roughly [-1, 1]. The clamp is relative to the CLIP's own maximum, so it
   must be applied after the whole spectrogram exists — doing it per frame would make
   a quiet frame next to a loud one look like silence.

"""

from __future__ import annotations

from typing import Any, Final

import numpy as np

#: Whisper's receptive field in seconds. The encoder graph has a FIXED input length,
#: so every chunk is padded or trimmed to exactly this — a shorter array is not a
#: shorter inference, it is a shape mismatch.
CHUNK_SECONDS: Final = 30.0

_LOG_FLOOR_DB: Final = 8.0


class MelConfigError(ValueError):
    """The pinned preprocessor config is missing something the front end needs."""


def mel_params(preprocessor_config: dict[str, Any]) -> dict[str, int]:
    """Pull the front-end parameters out of the pinned ``preprocessor_config.json``.

    Every value is REQUIRED and none is defaulted. A default here would let a re-pin
    to a model with a different front end (a 128-mel large-v3, say) silently keep the
    old geometry and produce a quietly worse transcript — the exact class of failure
    that is invisible in the output.
    """
    required = ("feature_size", "n_fft", "hop_length", "sampling_rate", "chunk_length")
    missing = [key for key in required if preprocessor_config.get(key) is None]
    if missing:
        raise MelConfigError(
            "preprocessor_config.json is missing "
            f"{', '.join(missing)} — refusing to guess the mel geometry, because a "
            "wrong front end degrades transcription without raising."
        )
    return {
        "n_mels": int(preprocessor_config["feature_size"]),
        "n_fft": int(preprocessor_config["n_fft"]),
        "hop_length": int(preprocessor_config["hop_length"]),
        "sampling_rate": int(preprocessor_config["sampling_rate"]),
        "chunk_length": int(preprocessor_config["chunk_length"]),
    }


def _hz_to_mel_slaney(freq: np.ndarray) -> np.ndarray:
    """Slaney mel: linear to 1 kHz, logarithmic above it."""
    f_min = 0.0
    f_sp = 200.0 / 3.0
    mels = (freq - f_min) / f_sp

    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0

    log_region = freq >= min_log_hz
    mels[log_region] = min_log_mel + np.log(freq[log_region] / min_log_hz) / logstep
    return mels


def _mel_to_hz_slaney(mels: np.ndarray) -> np.ndarray:
    """Inverse of :func:`_hz_to_mel_slaney`."""
    f_min = 0.0
    f_sp = 200.0 / 3.0
    freqs = f_min + f_sp * mels

    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0

    log_region = mels >= min_log_mel
    freqs[log_region] = min_log_hz * np.exp(logstep * (mels[log_region] - min_log_mel))
    return freqs


def mel_filterbank(*, n_mels: int, n_fft: int, sampling_rate: int) -> np.ndarray:
    """The Slaney-normalised triangular mel filterbank Whisper was trained with.

    Returns:
        ``(n_mels, n_fft // 2 + 1)`` float32. Rows are filters, columns FFT bins.

    Whisper ships this as a precomputed ``mel_filters.npz`` rather than computing it,
    which means the only way to be sure this agrees is to reproduce the construction
    exactly: ``n_mels + 2`` points spaced evenly ON THE MEL SCALE between 0 and
    Nyquist, mapped back to Hz, each filter rising across one interval and falling
    across the next, then area-normalised.
    """
    n_freqs = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sampling_rate / 2.0, n_freqs, dtype=np.float64)

    mel_min = _hz_to_mel_slaney(np.array([0.0]))[0]
    mel_max = _hz_to_mel_slaney(np.array([sampling_rate / 2.0]))[0]
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2)
    hz_points = _mel_to_hz_slaney(mel_points.copy())

    filters = np.zeros((n_mels, n_freqs), dtype=np.float64)
    for index in range(n_mels):
        f_low, f_centre, f_high = hz_points[index], hz_points[index + 1], hz_points[index + 2]
        rising = (fft_freqs - f_low) / (f_centre - f_low)
        falling = (f_high - fft_freqs) / (f_high - f_centre)
        filters[index] = np.maximum(0.0, np.minimum(rising, falling))

    # Slaney area normalisation. Without it a wide high band carries more energy than
    # a narrow low one purely because it is wider, and the spectrogram's balance no
    # longer matches what the encoder saw in training.
    enorm = 2.0 / (hz_points[2 : n_mels + 2] - hz_points[:n_mels])
    filters *= enorm[:, np.newaxis]
    return filters.astype(np.float32)


def log_mel_spectrogram(
    samples: np.ndarray,
    *,
    n_mels: int,
    n_fft: int,
    hop_length: int,
    sampling_rate: int,
    filters: np.ndarray | None = None,
) -> np.ndarray:
    """Whisper's log-mel features for one already-padded chunk.

    Args:
        samples: 1-D float32 audio. Pad or trim to the encoder's fixed length BEFORE
            calling — see :func:`pad_or_trim`. This function does not guess a length,
            because a silently padded chunk yields timestamps for audio that is not
            there.
        filters: Precomputed filterbank, to build it once per cold start rather than
            once per chunk.

    Returns:
        ``(n_mels, n_frames)`` float32, where ``n_frames == len(samples) // hop_length``
        — the final frame is dropped, matching Whisper, so that 480,000 samples give
        exactly 3,000 frames.
    """
    if filters is None:
        filters = mel_filterbank(n_mels=n_mels, n_fft=n_fft, sampling_rate=sampling_rate)

    # Centre the frames. Frame i then covers audio around i * hop / rate; without this
    # every timestamp is early by n_fft / 2 / rate = 12.5 ms, uniformly, which reads as
    # a slightly-late model rather than as a missing pad.
    padded = np.pad(samples, (n_fft // 2, n_fft // 2), mode="reflect")

    window = np.hanning(n_fft + 1)[:-1].astype(np.float32)
    n_frames = 1 + (len(padded) - n_fft) // hop_length
    frames = np.lib.stride_tricks.as_strided(
        padded,
        shape=(n_frames, n_fft),
        strides=(padded.strides[0] * hop_length, padded.strides[0]),
    )
    spectrum = np.fft.rfft(frames * window, axis=-1)
    power = (spectrum.real**2 + spectrum.imag**2).astype(np.float32)

    mel = filters @ power.T
    log_spec = np.log10(np.maximum(mel, 1e-10))

    # Clamp against the CLIP's maximum, not each frame's: a per-frame floor would make
    # a quiet frame beside a loud one indistinguishable from silence.
    log_spec = np.maximum(log_spec, log_spec.max() - _LOG_FLOOR_DB)
    log_spec = (log_spec + 4.0) / 4.0

    # Whisper drops the trailing frame so 30 s at hop 160 is exactly 3000 frames.
    expected_frames = len(samples) // hop_length
    return log_spec[:, :expected_frames].astype(np.float32)


def pad_or_trim(samples: np.ndarray, length: int) -> np.ndarray:
    """Force a chunk to the encoder's fixed input length.

    Zero-padded on the right when short. The caller must remember the TRUE duration:
    padding is silence the model may or may not transcribe, and cues landing beyond
    the real audio are the caller's to drop — which is why the handler tracks each
    chunk's real sample count separately from its padded one.
    """
    if len(samples) > length:
        return samples[:length]
    if len(samples) < length:
        return np.pad(samples, (0, length - len(samples)))
    return samples
