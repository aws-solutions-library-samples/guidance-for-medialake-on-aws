"""Strands Decider runtime on ONNX Runtime — a port of the upstream engine's semantics.

Every rule here mirrors ``strands_decider`` (GitHub main @ 3e94e9d8, vendored in the maintainers' reference tree):

* prompting.py   — ``render_state`` / ``render_question`` / ``_option_block``, the slot
                   binding, the ``<answer>`` pooling position, option character spans;
* infer.py       — ``_fit`` (question-first window with front truncation), option token
                   index from the tokenizer's offset mapping, temperatures by kind;
* vision.py      — images BEFORE the state text inside ``<state>`` as
                   ``<|vision_start|><|image_pad|>*n<|vision_end|>``, PIL backend, long side
                   <= 448, at most 4 images, M-RoPE positions for the prefix and
                   ``arange(n, n+Q) + delta`` for each question suffix, shared-prefix cache
                   forked per question;
* schema.py      — ``derive_confidence`` and ``derive_score_confidence``;
* transformers   — ``Qwen2VLImageProcessor`` (smart_resize to multiples of patch*merge,
                   BICUBIC, rescale 1/255, mean/std 0.5, patchify to [N, 1536]).

Parity against the upstream engine: 26 text+image cases, worst max|dp| 0.0158, 0 flips
(the parity run in the export spike). Any change here must re-run that gate.

No torch, no transformers: numpy + Pillow + tokenizers + onnxruntime.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

HIDDEN = 2048
VISION_START = "<|vision_start|>"
IMAGE_PAD = "<|image_pad|>"
VISION_END = "<|vision_end|>"
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
NOUL_SLOT_LABELS = ("false", "true")
NOUL_DEFAULT_CRITERIA = {
    "false": "the statement does not hold for this state",
    "true": "the statement holds for this state",
}

# Qwen3.5-2B-Base preprocessor_config.json @ b1485b2f
PATCH = 16
MERGE = 2
TEMPORAL_PATCH = 2
MIN_PIXELS = 65_536
MAX_PIXELS = 16_777_216
IMAGE_MEAN = 0.5
IMAGE_STD = 0.5

# Upstream engine defaults
IMAGE_LONG_SIDE = 448
MAX_IMAGES = 4
MAX_IMAGE_PIXELS = 4096 * 4096
MAX_QUESTION_FRACTION = 0.75


class DeciderRequestError(ValueError):
    """The request is malformed or outside the engine's fixed limits (HTTP 400/422)."""


# ───────────────────────────────────────────────────────────────────── prompting


def render_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    return json.dumps(content, indent=2, ensure_ascii=False, sort_keys=False)


@dataclass(frozen=True)
class RenderedQuestion:
    text: str
    slot_labels: tuple[str, ...]
    slot_descriptions: tuple[str, ...]
    kind: str
    option_spans: tuple[tuple[int, int], ...]

    @property
    def n_slots(self) -> int:
        return len(self.slot_labels)


def _option_block(pairs: list[tuple[str, str]]) -> tuple[str, list[tuple[int, int]]]:
    lines: list[str] = []
    spans: list[tuple[int, int]] = []
    cursor = 0
    for i, (name, desc) in enumerate(pairs):
        desc = " ".join((desc or "").split())
        line = f"{i + 1}. {name}" + (f" \u2014 {desc}" if desc else "")
        lines.append(line)
        spans.append((cursor, cursor + len(line)))
        cursor += len(line) + 1
    return "\n".join(lines), spans


def render_question(question: dict[str, Any]) -> RenderedQuestion:
    """``{"type": "noul"|"choice"|"score", "instructions": ..., "criteria": ...}`` -> text."""
    kind = question.get("type")
    instructions = render_content(question.get("instructions"))
    criteria = question.get("criteria")
    if kind == "noul":
        crit = {**NOUL_DEFAULT_CRITERIA, **(criteria or {})}
        pairs = [(lbl, render_content(crit[lbl])) for lbl in NOUL_SLOT_LABELS]
        header = "Decide whether the statement is true of the state."
    elif kind == "choice":
        if not isinstance(criteria, dict) or not criteria:
            raise DeciderRequestError("a choice question needs a non-empty criteria object")
        pairs = [(str(name), render_content(desc)) for name, desc in criteria.items()]
        header = "Select exactly one option."
    elif kind == "score":
        if not isinstance(criteria, list) or len(criteria) < 2:
            raise DeciderRequestError("a score question needs a criteria list of >= 2 levels")
        pairs = [(str(i), render_content(desc)) for i, desc in enumerate(criteria)]
        header = "Rate the state against the ordered levels below (lowest first)."
    else:
        raise DeciderRequestError(f"unknown question type {kind!r}")
    block, block_spans = _option_block(pairs)
    prefix = f'<question type="{kind}">\n{header}\n{instructions}\n<options>\n'
    text = prefix + block + "\n</options>\n</question>\n<answer>"
    base = len(prefix)
    return RenderedQuestion(
        text=text,
        slot_labels=tuple(n for n, _ in pairs),
        slot_descriptions=tuple((d or "").strip() for _, d in pairs),
        kind=kind,
        option_spans=tuple((base + s, base + e) for s, e in block_spans),
    )


def render_state(state: Any) -> str:
    return f"<state>\n{render_content(state)}\n</state>\n"


def render_image_state(state: Any, n_images: int) -> str:
    """Upstream ``vision.render_image_state``: image placeholders BEFORE the state text."""
    block = "\n".join(f"{VISION_START}{IMAGE_PAD}{VISION_END}" for _ in range(n_images))
    body = render_content(state)
    inner = f"{block}\n{body}" if body else block
    return f"<state>\n{inner}\n</state>\n"


def expand_image_tokens(prompt: str, tokens_per_image: list[int]) -> str:
    parts = prompt.split(IMAGE_PAD)
    if len(parts) - 1 != len(tokens_per_image):
        raise DeciderRequestError("image placeholder count does not match the image count")
    out = parts[0]
    for count, tail in zip(tokens_per_image, parts[1:], strict=True):
        out += IMAGE_PAD * count + tail
    return out


# ──────────────────────────────────────────────────────────────── confidences


def derive_confidence(probabilities: list[float]) -> float:
    n = len(probabilities)
    if n <= 1:
        return 1.0
    p_max = max(probabilities)
    return float(max(0.0, min(1.0, (n * p_max - 1.0) / (n - 1.0))))


def derive_score_confidence(probabilities: list[float], *, ordinal_smoothing: float = 0.0) -> float:
    n = len(probabilities)
    if n <= 1:
        return 1.0
    total = sum(probabilities)
    if total <= 0:
        return 0.0
    p = [x / total for x in probabilities]
    mean = sum(i * pi for i, pi in enumerate(p))
    var = sum(pi * (i - mean) ** 2 for i, pi in enumerate(p))
    sigma = var**0.5
    sigma_max = (n - 1) / 2.0
    sigma_floor = ordinal_smoothing**0.5 if ordinal_smoothing > 0 else 0.0
    if sigma_max <= sigma_floor:
        return 1.0 if sigma <= sigma_floor else 0.0
    conf = (sigma_max - sigma) / (sigma_max - sigma_floor)
    return float(max(0.0, min(1.0, conf)))


# ───────────────────────────────────────────────────────────────── images (PIL)


def decode_image(data: str, max_pixels: int = MAX_IMAGE_PIXELS) -> Image.Image:
    payload = re.sub(r"^data:image/[\w.+-]+;base64,", "", data.strip())
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as e:
        raise DeciderRequestError(f"image is not valid base64: {e}") from e
    return decode_image_bytes(raw, max_pixels)


def decode_image_bytes(raw: bytes, max_pixels: int = MAX_IMAGE_PIXELS) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(raw), formats=IMAGE_FORMATS)
    except Exception as e:
        raise DeciderRequestError(
            f"image could not be read as {'/'.join(IMAGE_FORMATS)}: {e}"
        ) from e
    w, h = img.size
    if w * h > max_pixels:
        raise DeciderRequestError(f"image is {w}x{h}; at most {max_pixels:,} pixels are accepted")
    try:
        img.load()
        img = ImageOps.exif_transpose(img)
    except Exception as e:
        raise DeciderRequestError(f"image could not be decoded: {e}") from e
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(white, rgba)
    return img.convert("RGB")


def fit_image(img: Image.Image, long_side: int = IMAGE_LONG_SIDE) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    if long_side and max(w, h) > long_side:
        s = long_side / max(w, h)
        img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.BICUBIC)
    return img


def smart_resize(
    height: int,
    width: int,
    factor: int = PATCH * MERGE,
    min_pixels: int = MIN_PIXELS,
    max_pixels: int = MAX_PIXELS,
) -> tuple[int, int]:
    h_bar = round(height / factor) * factor
    w_bar = round(width / factor) * factor
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def preprocess_images(images: list[Image.Image]) -> tuple[np.ndarray, np.ndarray]:
    """``Qwen2VLImageProcessor`` (PIL backend): -> (pixel_values [N, 1536], grid_thw [k, 3])."""
    patches_all: list[np.ndarray] = []
    grids: list[list[int]] = []
    for img in images:
        w, h = img.size
        rh, rw = smart_resize(h, w)
        if (rw, rh) != (w, h):
            img = img.resize((rw, rh), Image.BICUBIC)
        arr = np.asarray(img, dtype=np.float32) / 255.0  # [H, W, 3]
        arr = (arr - IMAGE_MEAN) / IMAGE_STD
        chw = arr.transpose(2, 0, 1)  # [3, H, W]
        gh, gw = rh // PATCH, rw // PATCH
        x = chw.reshape(3, gh // MERGE, MERGE, PATCH, gw // MERGE, MERGE, PATCH)
        # -> [gh/m, gw/m, m, m, 3, P, P]  (torch permute(0,2,5,3,6,1,4,7) without batch)
        x = x.transpose(1, 4, 2, 5, 0, 3, 6)
        x = np.repeat(x[..., None, :, :], TEMPORAL_PATCH, axis=-3)  # temporal duplicate
        patches = x.reshape(gh * gw, 3 * TEMPORAL_PATCH * PATCH * PATCH)
        patches_all.append(np.ascontiguousarray(patches, dtype=np.float32))
        grids.append([1, gh, gw])
    return np.concatenate(patches_all, axis=0), np.asarray(grids, dtype=np.int64)


def image_tokens_for_grid(grid_thw: np.ndarray) -> list[int]:
    m = MERGE * MERGE
    return [int(t * h * w) // m for t, h, w in grid_thw.tolist()]


def mrope_positions(
    ids: np.ndarray, grid_thw: np.ndarray, image_pad_id: int
) -> tuple[np.ndarray, int]:
    """Qwen2-VL ``get_rope_index`` for one sequence of text with image blocks.

    Returns ``positions [3, 1, n]`` and ``delta`` = (max position + 1) - n, the offset the
    question suffix adds to plain ``arange``. Text tokens advance all three rows together;
    an image occupies ``t*h*w/m^2`` tokens with (t, h, w) index rows starting at the
    current text position; text after it resumes at ``max(image positions) + 1``.
    """
    n = ids.shape[0]
    pos = np.zeros((3, n), dtype=np.int64)
    i = 0
    cur = 0
    img_i = 0
    while i < n:
        if ids[i] != image_pad_id:
            pos[:, i] = cur
            cur += 1
            i += 1
            continue
        t, h, w = (int(v) for v in grid_thw[img_i])
        lh, lw = h // MERGE, w // MERGE
        count = t * lh * lw
        tt = np.repeat(np.arange(t), lh * lw)
        hh = np.tile(np.repeat(np.arange(lh), lw), t)
        ww = np.tile(np.arange(lw), t * lh)
        pos[0, i : i + count] = cur + tt
        pos[1, i : i + count] = cur + hh
        pos[2, i : i + count] = cur + ww
        cur = int(pos[:, i : i + count].max()) + 1
        i += count
        img_i += 1
    delta = int(pos.max()) + 1 - n
    return pos[:, None, :], delta


# ──────────────────────────────────────────────────────────────────── the engine


@dataclass
class DeciderConfig:
    pointer_dim: int
    layer_norm_eps: float
    temperature: float
    temperature_by_kind: dict[str, float]
    ordinal_smoothing: float
    max_length: int
    model: str = ""
    revision: str = ""

    @classmethod
    def load(cls, path: Path) -> DeciderConfig:
        raw = json.loads(path.read_text())
        return cls(
            pointer_dim=int(raw["pointer_dim"]),
            layer_norm_eps=float(raw["layer_norm_eps"]),
            temperature=float(raw["temperature"]),
            temperature_by_kind=dict(raw["temperature_by_kind"]),
            ordinal_smoothing=float(raw["ordinal_smoothing"]),
            max_length=int(raw["max_length"]),
            model=str(raw.get("model", "")),
            revision=str(raw.get("revision", "")),
        )


@dataclass
class Answer:
    kind: str
    probabilities: dict[str, float]
    choice: str | None = None
    score: float | None = None
    legend: dict[str, str] | None = None
    noul: float | None = None
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.kind,
            "probabilities": self.probabilities,
            "confidence": round(self.confidence, 4),
        }
        if self.kind == "choice":
            out["choice"] = self.choice
        elif self.kind == "score":
            out["score"] = self.score
            out["legend"] = self.legend
        else:
            out["noul"] = self.noul
        return out


@dataclass
class Usage:
    prefix_tokens: int
    question_tokens: int
    images: int
    image_tokens: int
    stage_ms: dict[str, int] = field(default_factory=dict)


class DeciderEngine:
    """Loads the bundle once per execution environment; answers requests."""

    def __init__(self, model_dir: str | Path, *, threads: int) -> None:
        from tokenizers import Tokenizer  # noqa: PLC0415

        root = Path(model_dir)
        self.cfg = DeciderConfig.load(root / "decider_config.json")
        self.tok = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.image_pad_id = self.tok.token_to_id(IMAGE_PAD)
        self.vision_end_id = self.tok.token_to_id(VISION_END)
        if self.image_pad_id is None or self.vision_end_id is None:
            raise RuntimeError("tokenizer lacks the Qwen vision special tokens")

        D = self.cfg.pointer_dim
        flat = np.load(root / "head.npy")
        sizes = [HIDDEN, HIDDEN, D * HIDDEN, D, D * HIDDEN, D]
        nw, nb, qw, qb, kw, kb = np.split(flat.astype(np.float32), np.cumsum(sizes)[:-1])
        self.norm_w, self.norm_b, self.q_b, self.k_b = nw, nb, qb, kb
        self.q_w, self.k_w = qw.reshape(D, HIDDEN), kw.reshape(D, HIDDEN)

        # Heavy, and absent where the tests run: imported here so the tokenizer, prompt
        # and pointer-head logic stay testable without the inference runtime (the same
        # convention as ct2-asr's faster_whisper import). The image's base provides it.
        import onnxruntime as ort  # noqa: PLC0415

        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = max(1, int(threads))
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        prov = ["CPUExecutionProvider"]
        self.embed = ort.InferenceSession(str(root / "embed_tokens.onnx"), so, providers=prov)
        self.decoder = ort.InferenceSession(
            str(root / "decoder_model_merged_q8.onnx"), so, providers=prov
        )
        self.vision = ort.InferenceSession(str(root / "vision_encoder_q8.onnx"), so, providers=prov)
        self._outputs = [o.name for o in self.decoder.get_outputs()]
        self._inputs = {i.name: i for i in self.decoder.get_inputs()}
        self._dt = np.float16 if "float16" in self._inputs["inputs_embeds"].type else np.float32

    # ----- tokenisation helpers (tokenizers lib; add_special_tokens like HF) -----
    def _encode(self, text: str, *, special: bool) -> tuple[list[int], list[tuple[int, int]]]:
        enc = self.tok.encode(text, add_special_tokens=special)
        return list(enc.ids), [tuple(o) for o in enc.offsets]

    def _fit(
        self, state_text: str, questions: list[RenderedQuestion]
    ) -> tuple[list[int], list[list[int]], list[list[tuple[int, int]]]]:
        """Upstream ``_fit`` (non-strict): question reserve first, state loses its end."""
        max_len = self.cfg.max_length
        q_ids: list[list[int]] = []
        q_offs: list[list[tuple[int, int]]] = []
        for rq in questions:
            ids, offs = self._encode(rq.text, special=False)
            q_ids.append(ids)
            q_offs.append(offs)
        longest = max(len(x) for x in q_ids)
        reserve = min(longest, max(1, int(max_len * MAX_QUESTION_FRACTION)))
        cut = [max(0, len(x) - reserve) for x in q_ids]
        q_ids = [x[c:] for x, c in zip(q_ids, cut, strict=True)]
        q_offs = [o[c:] for o, c in zip(q_offs, cut, strict=True)]
        state_budget = max(1, max_len - reserve)
        s_ids, _ = self._encode(state_text, special=True)
        return s_ids[:state_budget], q_ids, q_offs

    @staticmethod
    def _option_token_index(
        offsets: list[tuple[int, int]], spans: tuple[tuple[int, int], ...]
    ) -> list[int]:
        out: list[int] = []
        for s, e in spans:
            last = -1
            for j, (lo, hi) in enumerate(offsets):
                if hi <= lo:
                    continue
                if lo >= s and hi <= e:
                    last = j
            if last < 0:
                raise DeciderRequestError(
                    f"option span ({s},{e}) has no tokens left; the prompt was truncated "
                    "through its option list"
                )
            out.append(last)
        return out

    # ----- ONNX plumbing -----
    def _zero_past(self) -> dict[str, np.ndarray]:
        f = {}
        for name, info in self._inputs.items():
            if name.startswith("past_"):
                shape = [
                    1 if d == "batch_size" else (0 if isinstance(d, str) else d) for d in info.shape
                ]
                f[name] = np.zeros(shape, np.float16 if "float16" in info.type else np.float32)
        return f

    def _present_to_past(self, values: list[np.ndarray]) -> dict[str, np.ndarray]:
        past = {}
        for name, v in zip(self._outputs, values, strict=True):
            if name.startswith("present_conv"):
                past[name.replace("present_conv", "past_conv")] = v
            elif name.startswith("present_recurrent"):
                past[name.replace("present_recurrent", "past_recurrent")] = v
            elif name.startswith("present."):
                past[name.replace("present.", "past_key_values.", 1)] = v
        return past

    def _head(self, hidden: np.ndarray, opt_idx: list[int], kind: str) -> np.ndarray:
        h = hidden.astype(np.float32)
        mu = h.mean(-1, keepdims=True)
        var = ((h - mu) ** 2).mean(-1, keepdims=True)
        h = (h - mu) / np.sqrt(var + self.cfg.layer_norm_eps) * self.norm_w + self.norm_b
        d = h[-1] @ self.q_w.T + self.q_b
        o = h[opt_idx] @ self.k_w.T + self.k_b
        temp = self.cfg.temperature_by_kind.get(kind, self.cfg.temperature)
        logits = (o @ d) * self.cfg.pointer_dim**-0.5 / temp
        e = np.exp(logits - logits.max())
        return e / e.sum()

    # ----- the request -----
    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        images: list[Image.Image] | None = None,
    ) -> tuple[dict[str, Answer], Usage]:
        import time  # noqa: PLC0415

        if not questions:
            raise DeciderRequestError("at least one question is required")
        images = images or []
        if len(images) > MAX_IMAGES:
            raise DeciderRequestError(f"{len(images)} images; at most {MAX_IMAGES} are accepted")
        names = list(questions)
        rendered = [render_question(questions[n]) for n in names]
        stage: dict[str, int] = {}

        # --- prefix: text (+ images) -----------------------------------------
        t0 = time.perf_counter()
        if images:
            fitted = [fit_image(im) for im in images]
            pixel_values, grid_thw = preprocess_images(fitted)
            counts = image_tokens_for_grid(grid_thw)
            state_text = expand_image_tokens(render_image_state(state, len(images)), counts)
        else:
            pixel_values = grid_thw = None
            counts = []
            state_text = render_state(state)
        s_ids, q_ids, q_offs = self._fit(state_text, rendered)
        if images:
            # never cut through the image block (upstream raises the same way)
            keep = (
                max(i for i, t in enumerate(s_ids) if t == self.vision_end_id) + 1
                if self.vision_end_id in s_ids
                else 0
            )
            if keep == 0 or s_ids.count(self.image_pad_id) != sum(counts):
                raise DeciderRequestError(
                    "the images take more than the state budget; send fewer or smaller images"
                )
        s = np.asarray([s_ids], dtype=np.int64)
        n = s.shape[1]
        emb = self.embed.run(None, {"input_ids": s})[0][0]
        if images:
            feats = self.vision.run(
                None, {"pixel_values": pixel_values, "image_grid_thw": grid_thw}
            )[0]
            pad_pos = np.flatnonzero(s[0] == self.image_pad_id)
            emb[pad_pos] = feats
            positions, delta = mrope_positions(s[0], grid_thw, self.image_pad_id)
        else:
            positions = np.tile(np.arange(n, dtype=np.int64), (3, 1, 1))
            delta = 0
        stage["prepare_ms"] = round((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        prefill = self.decoder.run(
            self._outputs,
            {
                "inputs_embeds": emb[None].astype(self._dt),
                "attention_mask": np.ones((1, n), np.int64),
                "position_ids": positions,
                "num_logits_to_keep": np.array(0, np.int64),
                **self._zero_past(),
            },
        )
        past = self._present_to_past(prefill)
        stage["prefix_ms"] = round((time.perf_counter() - t0) * 1000)

        # --- questions, each forked from the same prefix cache ---------------
        t0 = time.perf_counter()
        answers: dict[str, Answer] = {}
        q_total = 0
        for name, rq, ids, offs in zip(names, rendered, q_ids, q_offs, strict=True):
            q = np.asarray([ids], dtype=np.int64)
            Q = q.shape[1]
            q_total += Q
            qe = self.embed.run(None, {"input_ids": q})[0].astype(self._dt)
            pos = np.broadcast_to(np.arange(n, n + Q, dtype=np.int64) + delta, (3, 1, Q)).copy()
            hidden = self.decoder.run(
                ["last_hidden_state"],
                {
                    "inputs_embeds": qe,
                    "attention_mask": np.ones((1, n + Q), np.int64),
                    "position_ids": pos,
                    "num_logits_to_keep": np.array(0, np.int64),
                    **past,
                },
            )[0][0]
            opt_idx = self._option_token_index(offs, rq.option_spans)
            probs = self._head(hidden, opt_idx, rq.kind)
            answers[name] = self._to_answer(rq, [float(p) for p in probs])
        stage["questions_ms"] = round((time.perf_counter() - t0) * 1000)
        usage = Usage(
            prefix_tokens=n,
            question_tokens=q_total,
            images=len(images),
            image_tokens=sum(counts),
            stage_ms=stage,
        )
        return answers, usage

    def _to_answer(self, rq: RenderedQuestion, probs: list[float]) -> Answer:
        by_label = {lbl: round(p, 4) for lbl, p in zip(rq.slot_labels, probs, strict=True)}
        if rq.kind == "noul":
            return Answer(
                kind="noul",
                probabilities=by_label,
                noul=round(float(probs[rq.slot_labels.index("true")]), 4),
                confidence=derive_confidence(probs),
            )
        if rq.kind == "choice":
            best = max(by_label, key=lambda k: by_label[k])
            return Answer(
                kind="choice",
                probabilities=by_label,
                choice=best,
                confidence=derive_confidence(probs),
            )
        expected = sum(int(l) * p for l, p in zip(rq.slot_labels, probs, strict=True))
        legend = {
            l: d
            for l, d in sorted(
                zip(rq.slot_labels, rq.slot_descriptions, strict=True), key=lambda kv: int(kv[0])
            )
        }
        ordered = [by_label[str(i)] for i in range(len(by_label))]
        return Answer(
            kind="score",
            probabilities={str(i): v for i, v in enumerate(ordered)},
            score=round(float(expected), 4),
            legend=legend,
            confidence=derive_score_confidence(
                ordered, ordinal_smoothing=self.cfg.ordinal_smoothing
            ),
        )
