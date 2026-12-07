#!/usr/bin/env python3
"""CTC forced alignment against m2cv6's own wav2vec2 aligner graph.

Proves the missing step in the native diarization port: turn a transcript plus audio
into WORD timings, which is what `split-sentences-submit` requires and nothing in the
port currently produces.

Uses m2cv6's exact artifact (`model_quantized.onnx`, 33-token lowercase vocab,
Wav2Vec2FeatureExtractor / 16 kHz / do_normalize) so the result is the same
computation m2cv6's "Run whisper, align, sentence splitting models" step performs.

usage: forced_align.py <16k mono wav> <transcript.txt|-> [--json out.json]
"""

from __future__ import annotations

import json
import re
import sys
import wave

import numpy as np
import onnxruntime as ort

MODEL = "/tmp/align/model_quantized.onnx"
VOCAB = "/tmp/align/vocab.json"
#: wav2vec2 conv stack total stride at 16 kHz — 320 samples == 20 ms per frame.
SAMPLES_PER_FRAME = 320
SAMPLE_RATE = 16000
BLANK = 0
WORD_DELIM = "|"


def read_wav_mono16k(path: str) -> np.ndarray:
    with wave.open(path, "rb") as fh:
        if fh.getnchannels() != 1 or fh.getframerate() != SAMPLE_RATE:
            raise SystemExit(
                f"{path}: need 16 kHz mono, got {fh.getframerate()} Hz / {fh.getnchannels()} ch"
            )
        if fh.getsampwidth() != 2:
            raise SystemExit(f"{path}: need 16-bit PCM")
        raw = fh.readframes(fh.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def normalize(x: np.ndarray) -> np.ndarray:
    """`do_normalize: true` — zero mean, unit variance, as Wav2Vec2FeatureExtractor does."""
    return (x - x.mean()) / np.sqrt(x.var() + 1e-7)


def tokenize(text: str, vocab: dict[str, int]) -> tuple[list[int], list[str]]:
    """Transcript → CTC target ids, plus the word each id belongs to.

    The vocab is 33 lowercase tokens: a-z, apostrophe, hyphen, and `|` for a word
    boundary. Anything else (punctuation, digits, casing) is dropped — alignment is
    over the ACOUSTIC alphabet, not the rendered transcript, which is exactly why the
    caller must keep its own word list rather than re-deriving one from this string.
    """
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    ids: list[int] = []
    owner: list[int] = []
    kept_words: list[str] = []
    for word in words:
        chars = [c for c in word.lower() if c in vocab and c != WORD_DELIM]
        if not chars:
            continue
        index = len(kept_words)
        kept_words.append(word)
        if ids:
            ids.append(vocab[WORD_DELIM])
            owner.append(-1)
        for c in chars:
            ids.append(vocab[c])
            owner.append(index)
    return ids, kept_words, owner


def log_softmax(x: np.ndarray) -> np.ndarray:
    m = x.max(axis=-1, keepdims=True)
    e = x - m
    return e - np.log(np.exp(e).sum(axis=-1, keepdims=True))


def align(logprobs: np.ndarray, targets: list[int]) -> list[int]:
    """Viterbi forced alignment over the standard CTC trellis.

    Returns the target index assigned to each frame (-1 for blank). Frames are the
    time axis; the extended target sequence interleaves blanks so a repeated symbol
    cannot collapse.

    Implemented with an explicit trellis rather than a library so the port owns the
    one arithmetic step it cannot verify from outside: an off-by-one here shifts every
    word boundary, which the DER would report as diffuse confusion.
    """
    num_frames = logprobs.shape[0]
    # Extended sequence: blank, t0, blank, t1, blank, ...
    ext: list[int] = [BLANK]
    for t in targets:
        ext.append(t)
        ext.append(BLANK)
    size = len(ext)
    if num_frames < size // 2:
        raise SystemExit(
            f"audio too short to hold the transcript: {num_frames} frames for {len(targets)} tokens"
        )

    neg = -1e30
    score = np.full(size, neg, dtype=np.float64)
    back = np.zeros((num_frames, size), dtype=np.int8)
    score[0] = logprobs[0, ext[0]]
    if size > 1:
        score[1] = logprobs[0, ext[1]]

    for frame in range(1, num_frames):
        emit = logprobs[frame, ext]
        stay = score
        prev = np.concatenate(([neg], score[:-1]))
        # A skip is legal only from a blank into a symbol that differs from the
        # symbol two positions back — the rule that keeps a doubled letter from
        # collapsing into one.
        skip = np.full(size, neg, dtype=np.float64)
        if size > 2:
            allowed = np.array(
                [s > 1 and ext[s] != BLANK and ext[s] != ext[s - 2] for s in range(size)]
            )
            shifted = np.concatenate(([neg, neg], score[:-2]))
            skip = np.where(allowed, shifted, neg)
        stacked = np.vstack((stay, prev, skip))
        choice = stacked.argmax(axis=0)
        score = stacked[choice, np.arange(size)] + emit
        back[frame] = choice.astype(np.int8)

    # Terminate on the last symbol or the trailing blank, whichever scored better.
    position = size - 1 if score[size - 1] >= score[size - 2] else size - 2
    path = np.full(num_frames, -1, dtype=np.int64)
    for frame in range(num_frames - 1, -1, -1):
        path[frame] = position
        position -= int(back[frame][position])
    # Map extended positions back to target indices; blanks become -1.
    out: list[int] = []
    for pos in path:
        out.append(-1 if ext[pos] == BLANK else (pos - 1) // 2)
    return out


def main() -> None:
    wav_path = sys.argv[1]
    if sys.argv[2] == "-":
        text = sys.stdin.read()
    else:
        with open(sys.argv[2]) as fh:
            text = fh.read()

    with open(VOCAB) as fh:
        vocab = json.load(fh)
    audio = read_wav_mono16k(wav_path)
    ids, words, owner = tokenize(text, vocab)
    print(f"audio {len(audio) / SAMPLE_RATE:.2f}s | {len(words)} words | {len(ids)} tokens")

    sess = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
    logits = sess.run(["logits"], {"input_values": normalize(audio)[None, :]})[0][0]
    print(
        f"logits {logits.shape} → {logits.shape[0] * SAMPLES_PER_FRAME / SAMPLE_RATE:.2f}s covered"
    )

    path = align(log_softmax(logits.astype(np.float64)), ids)

    # Frames → per-word spans.
    spans: dict[int, list[int]] = {}
    for frame, target in enumerate(path):
        if target < 0:
            continue
        w = owner[target]
        if w < 0:
            continue
        spans.setdefault(w, []).append(frame)

    out = []
    for index, word in enumerate(words):
        frames = spans.get(index)
        if not frames:
            continue
        out.append(
            {
                "word": word,
                "start": round(min(frames) * SAMPLES_PER_FRAME / SAMPLE_RATE, 3),
                "end": round((max(frames) + 1) * SAMPLES_PER_FRAME / SAMPLE_RATE, 3),
            }
        )

    print(f"aligned {len(out)}/{len(words)} words\n")
    for w in out[:25]:
        print(f"  {w['start']:7.2f} - {w['end']:7.2f}  {w['word']}")
    if "--json" in sys.argv:
        dest = sys.argv[sys.argv.index("--json") + 1]
        with open(dest, "w") as fh:
            json.dump({"words": out}, fh, indent=1)
        print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
