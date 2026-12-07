"""Text ONNX inference Lambda — sentence segmentation (SaT).

Separate from ``onnx-audio-inference`` because SaT is not an audio model. Its graph
takes ``input_ids`` + ``attention_mask`` and answers ``logits[batch, sequence, 1]`` — a
per-token sentence-boundary probability. Putting an XLM-R subword tokenizer inside an
audio container would make that container's "reads a WAV" contract a lie, and there is
nothing shared between the two beyond the ONNX runtime the base already provides.

WHY THIS ONE TAKES A DEPENDENCY WHERE onnx-asr DID NOT

``onnx-asr`` reimplements Whisper's front end and tokenizer rather than importing
``transformers``, and its Dockerfile explains why: only the tokenizer's DECODE direction
is needed (ids to text, a vocabulary lookup plus the byte-level unicode inverse), and
"the BPE merge machinery is encode-only and never runs here".

Here it does run. This needs ENCODE, and XLM-R's tokenizer is SentencePiece **Unigram**
with a ``Precompiled`` normalizer — a 316 KB serialized charsmap, a compiled trie rather
than a list of rules. Reimplementing Viterbi over a 250,002-entry unigram vocabulary is
merely tedious; reimplementing the charsmap is a re-derivation of a binary artifact, and
it would diverge on exactly the non-ASCII text the Korean path is meant to support —
silently, as a slightly different tokenisation and therefore slightly different
sentence boundaries. So this image installs ``tokenizers``: 9.9 MB, no torch, and it
loads the pinned ``tokenizer.json`` exactly.

"""

from __future__ import annotations

import logging
from typing import Any, Final

import numpy as np

try:  # pragma: no cover - import shape differs between the image and the tests
    import assets
    import chunking
except ImportError:  # pragma: no cover
    from . import assets, chunking  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

#: Cap on the text one invocation will segment. A transcript far beyond this is a sign
#: the caller passed a whole asset where it meant a chunk, and windowing 10 MB of text
#: 512 tokens at a time inside one Lambda would time out rather than answer.
MAX_TEXT_CHARS: Final = 1_000_000

_MODEL_CACHE: dict[str, Any] = {}


class InferenceRequestError(ValueError):
    """A caller-fixable problem: bad shape, missing field, over a cap.

    THE CLASS NAME IS A WIRE CONTRACT, not a local choice. A Lambda function error
    arrives at the Models Service as a 200 with ``FunctionError`` set, and
    ``internal-lambda.ts`` splits caller-fixable from retryable by matching the
    ``errorType`` string against exactly ``InferenceRequestError`` and
    ``TranscriptionRequestError``. Anything else is classified as an infrastructure
    failure and RETRIED. So a differently named request error turns a 4xx the caller
    could fix into a retried 5xx — same behaviour ``onnx-inference`` names this way for.
    """


class ModelMismatchError(RuntimeError):
    """The loaded graph is not the token-classification graph this expects."""


def _sigmoid(x: np.ndarray) -> np.ndarray:
    # float32 first: the graph is an fp16 export, and exp() on float16 saturates well
    # inside the range these logits occupy.
    return 1.0 / (1.0 + np.exp(-x.astype(np.float32)))


def _numpy_dtype(onnx_type: str) -> Any:
    """Map an ORT type string to a numpy dtype.

    The mask's dtype is an EXPORT DETAIL, not part of the model. This export declares
    ``attention_mask`` as ``tensor(float16)``; the obvious int64 is rejected outright
    with a type error naming the tensor rather than the mismatch. Discovered from the
    session, so a re-pin that exports int64 keeps working.
    """
    mapping = {
        "tensor(float16)": np.float16,
        "tensor(float)": np.float32,
        "tensor(double)": np.float64,
        "tensor(int64)": np.int64,
        "tensor(int32)": np.int32,
    }
    if onnx_type not in mapping:
        raise ModelMismatchError(f"unsupported graph input type {onnx_type!r}")
    return mapping[onnx_type]


def infer_probabilities(
    token_ids: list[int],
    session: Any,
    *,
    max_tokens: int = chunking.MAX_SEQUENCE_TOKENS,
    stride: int = chunking.DEFAULT_STRIDE_TOKENS,
) -> list[float]:
    """Per-token boundary probability for the whole sequence, windowed and stitched."""
    windows = chunking.plan_token_windows(len(token_ids), max_tokens=max_tokens, stride=stride)
    if not windows:
        return []

    specs = {i.name: i.type for i in session.get_inputs()}
    for required in ("input_ids", "attention_mask"):
        if required not in specs:
            raise ModelMismatchError(
                f"graph has no {required!r} input (has {sorted(specs)}) — this image "
                "serves token-classification graphs"
            )
    mask_dtype = _numpy_dtype(specs["attention_mask"])
    ids_dtype = _numpy_dtype(specs["input_ids"])

    per_window: list[list[float]] = []
    for window in windows:
        ids = np.asarray([token_ids[window.start : window.end]], dtype=ids_dtype)
        mask = np.ones(ids.shape, dtype=mask_dtype)
        logits = session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        array = np.asarray(logits)
        if array.ndim != 3 or array.shape[-1] != 1:
            raise ModelMismatchError(
                f"expected logits [batch, sequence, 1], got {list(array.shape)}"
            )
        per_window.append([float(p) for p in _sigmoid(array[0, :, 0])])

    return chunking.stitch_probabilities(per_window, windows, len(token_ids))


def _tokenizer(paths: dict[str, str]) -> Any:
    path = paths[assets.TOKENIZER_MEMBER]
    cached = _MODEL_CACHE.get(f"tok:{path}")
    if cached is not None:
        return cached

    from tokenizers import Tokenizer  # noqa: PLC0415 — installed only in the image

    tokenizer = Tokenizer.from_file(path)
    _MODEL_CACHE[f"tok:{path}"] = tokenizer
    return tokenizer


def _session(paths: dict[str, str], member: str, context: Any = None) -> Any:
    path = paths[member]
    cached = _MODEL_CACHE.get(f"ort:{path}")
    if cached is not None:
        return cached

    import ort_init  # noqa: PLC0415 — provided by onnx-runtime-base, absent in tests

    session = ort_init.make_session(path, context)
    _MODEL_CACHE[f"ort:{path}"] = session
    return session


def segment_text(
    text: str,
    tokenizer: Any,
    session: Any,
    *,
    threshold: float = chunking.DEFAULT_THRESHOLD,
    max_tokens: int = chunking.MAX_SEQUENCE_TOKENS,
    stride: int = chunking.DEFAULT_STRIDE_TOKENS,
) -> list[chunking.SentenceSpan]:
    """Split ``text`` into sentences, reported as character spans over the input."""
    encoded = tokenizer.encode(text)
    probabilities = infer_probabilities(
        list(encoded.ids), session, max_tokens=max_tokens, stride=stride
    )
    return chunking.sentences_from_boundaries(
        text, list(encoded.offsets), probabilities, threshold=threshold
    )


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """``{text, threshold?}`` in, ``{sentences: [{index, start, end, text}]}`` out.

    Spans are half-open character ranges over the text EXACTLY as submitted, which is
    what lets the caller map a sentence onto word timings without reconstructing text
    from tokens.
    """
    request = event or {}
    text = request.get("text")
    if not isinstance(text, str) or not text.strip():
        raise InferenceRequestError("text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS:
        raise InferenceRequestError(
            f"text is {len(text)} characters, over the {MAX_TEXT_CHARS} cap — segment "
            "per chunk rather than per asset"
        )

    threshold = float(request.get("threshold", chunking.DEFAULT_THRESHOLD))
    if not 0.0 < threshold < 1.0:
        raise InferenceRequestError(f"threshold must be in (0, 1), got {threshold}")

    bundle = assets.bundle_from_env()
    paths = assets.ensure_bundle(bundle)
    graph = assets.graph_member(bundle)

    spans = segment_text(
        text,
        _tokenizer(paths),
        _session(paths, graph, context),
        threshold=threshold,
    )

    logger.info(
        "segmented text into sentences",
        extra={"chars": len(text), "sentences": len(spans), "threshold": threshold},
    )
    return {
        "task": "sentence-segmentation",
        "numSentences": len(spans),
        "threshold": threshold,
        "sentences": [
            {"index": s.index, "start": s.start, "end": s.end, "text": s.text} for s in spans
        ],
    }


__all__ = [
    "MAX_TEXT_CHARS",
    "ModelMismatchError",
    "InferenceRequestError",
    "handler",
    "infer_probabilities",
    "segment_text",
]
