"""Tests for the Decider runtime port.

Three tiers, so the cheap ones run everywhere and the expensive ones where the bundle is:

1. Pure functions (always): prompting text, option spans, confidences, smart_resize,
   patch geometry, M-RoPE on synthetic sequences.
2. Fixture checks (needs ``tokenizer.json`` + the parity fixtures): our tokenisation of the
   rendered prompts reproduces upstream's recorded ``state_ids`` / ``question_ids``; our
   PIL preprocessing of the fixture frames reproduces upstream's ``pixel_values`` and
   ``image_grid_thw``; our M-RoPE reproduces the recorded prefix positions and delta.
3. End-to-end parity (needs the whole bundle): the engine's probabilities match upstream's
   within the gate (max|dp| <= 0.03, no argmax flip on non-tied questions).

Set ``DECIDER_MODEL_DIR`` to a directory holding the bundle (and ``tokenizer.json``) and
``DECIDER_PARITY_DIR`` to the parity results directory of the model export to enable tiers 2–3.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import decider_runtime as rt  # noqa: E402

MODEL_DIR = os.environ.get("DECIDER_MODEL_DIR")
PARITY_DIR = os.environ.get("DECIDER_PARITY_DIR")


# ───────────────────────────────────────────────────────────────── tier 1: pure


def test_render_question_choice_numbering_and_spans():
    rq = rt.render_question(
        {
            "type": "choice",
            "instructions": "Which team?",
            "criteria": {"billing": "", "sales": "money in", "retail": ""},
        }
    )
    assert rq.kind == "choice" and rq.slot_labels == ("billing", "sales", "retail")
    assert rq.text.endswith("</options>\n</question>\n<answer>")
    lines = [rq.text[s:e] for s, e in rq.option_spans]
    assert lines == ["1. billing", "2. sales \u2014 money in", "3. retail"]


def test_render_question_noul_defaults_and_score_levels():
    noul = rt.render_question({"type": "noul", "instructions": "Urgent?"})
    assert noul.slot_labels == ("false", "true") and "does not hold" in noul.text
    score = rt.render_question(
        {"type": "score", "instructions": "How?", "criteria": ["calm", "mad", "furious"]}
    )
    assert score.slot_labels == ("0", "1", "2") and score.slot_descriptions == (
        "calm",
        "mad",
        "furious",
    )


def test_render_state_and_image_state():
    assert rt.render_state("hi") == "<state>\nhi\n</state>\n"
    s = rt.render_image_state("ctx", 2)
    assert s.count(rt.IMAGE_PAD) == 2 and s.index(rt.VISION_END) < s.index("ctx")
    assert rt.expand_image_tokens(s, [3, 4]).count(rt.IMAGE_PAD) == 7


def test_confidences_match_upstream_formulas():
    assert rt.derive_confidence([0.25, 0.25, 0.25, 0.25]) == 0.0
    assert rt.derive_confidence([1.0, 0.0, 0.0]) == 1.0
    assert rt.derive_confidence([0.7, 0.3]) == pytest.approx(0.4)
    assert rt.derive_score_confidence([1.0, 0.0, 0.0]) == 1.0
    assert rt.derive_score_confidence([0.5, 0.0, 0.5]) == 0.0  # bimodal -> worst
    assert 0.0 < rt.derive_score_confidence([0.0, 0.5, 0.5], ordinal_smoothing=0.1) < 1.0


def test_smart_resize_and_patch_geometry():
    assert rt.smart_resize(252, 448) == (256, 448)
    assert rt.smart_resize(448, 448) == (448, 448)
    # 320x180 is below min_pixels (65,536): the processor scales UP to 352x192 (12x22 grid)
    assert rt.smart_resize(180, 320) == (192, 352)
    assert rt.image_tokens_for_grid(np.array([[1, 28, 28]])) == [196]
    assert rt.image_tokens_for_grid(np.array([[1, 12, 20]])) == [60]


def test_preprocess_images_shape_and_normalisation():
    from PIL import Image

    img = Image.new("RGB", (320, 180), (255, 255, 255))
    pix, grid = rt.preprocess_images([img])
    assert grid.tolist() == [[1, 12, 22]]  # 352x192 after the min_pixels upscale
    assert pix.shape == (264, 1536) and pix.dtype == np.float32
    assert np.allclose(pix, 1.0)  # (1 - 0.5) / 0.5


def test_mrope_text_only_and_with_image():
    pad = 999
    ids = np.array([1, 2, 3], dtype=np.int64)
    pos, delta = rt.mrope_positions(ids, np.zeros((0, 3), np.int64), pad)
    assert pos.shape == (3, 1, 3) and pos[0, 0].tolist() == [0, 1, 2] and delta == 0
    # 2 text, one 1x4x4 image (4 merged tokens -> 2x2 grid), 1 text
    ids = np.array([1, 2, pad, pad, pad, pad, 3], dtype=np.int64)
    pos, delta = rt.mrope_positions(ids, np.array([[1, 4, 4]]), pad)
    assert pos[0, 0].tolist() == [0, 1, 2, 2, 2, 2, 4]  # t row: image at 2, text resumes at 4
    assert pos[1, 0].tolist() == [0, 1, 2, 2, 3, 3, 4]  # h row
    assert pos[2, 0].tolist() == [0, 1, 2, 3, 2, 3, 4]  # w row
    assert delta == 5 - 7


# ───────────────────────────────────────────────── tier 2: fixtures (tokenizer)


def _records():
    return json.loads((Path(PARITY_DIR) / "reference.json").read_text())


needs_tokenizer = pytest.mark.skipif(
    not (MODEL_DIR and (Path(MODEL_DIR) / "tokenizer.json").exists() and PARITY_DIR),
    reason="needs DECIDER_MODEL_DIR/tokenizer.json and DECIDER_PARITY_DIR",
)


@pytest.fixture(scope="module")
def tok():
    from tokenizers import Tokenizer

    return Tokenizer.from_file(str(Path(MODEL_DIR) / "tokenizer.json"))


@needs_tokenizer
def test_text_fixture_tokenisation_matches_upstream(tok):
    for rec in (r for r in _records() if r["kind"] == "text"):
        req = rec["request"]
        state_text = rt.render_state(req["state"])
        s_ids = tok.encode(state_text, add_special_tokens=True).ids
        for case in rec["cases"]:
            rq = rt.render_question(req["questions"][case["question"]])
            enc = tok.encode(rq.text, add_special_tokens=False)
            assert s_ids == case["state_ids"], (rec["id"], "state ids")
            assert list(enc.ids) == case["question_ids"], (rec["id"], case["question"])
            # option positions: upstream recorded them relative to the whole prompt
            opt = rt.DeciderEngine._option_token_index(
                [tuple(o) for o in enc.offsets], rq.option_spans
            )
            assert [len(s_ids) + i for i in opt] == case["opt_idx"], (rec["id"], case["question"])


@needs_tokenizer
def test_image_fixture_preprocessing_and_mrope_match_upstream(tok):
    from PIL import Image

    pad = tok.token_to_id(rt.IMAGE_PAD)
    for rec in (r for r in _records() if r["kind"] == "image"):
        frames = [Image.open(Path(PARITY_DIR) / "frames" / f).convert("RGB") for f in rec["frames"]]
        fitted = [rt.fit_image(im) for im in frames]
        assert [list(im.size) for im in fitted] == rec["image_sizes_after_fit"], rec["id"]
        pix, grid = rt.preprocess_images(fitted)
        assert grid.tolist() == rec["image_grid_thw"], rec["id"]
        ref_pix = np.load(Path(PARITY_DIR) / rec["pixel_values_file"])
        assert pix.shape == ref_pix.shape, rec["id"]
        # PIL BICUBIC on uint8 then float math: identical up to float32 rounding
        assert np.abs(pix - ref_pix).max() < 1e-4, (rec["id"], float(np.abs(pix - ref_pix).max()))
        counts = rt.image_tokens_for_grid(grid)
        assert counts == rec["image_tokens"], rec["id"]
        state_text = rt.expand_image_tokens(
            rt.render_image_state(rec["state_text"], len(frames)), counts
        )
        s_ids = tok.encode(state_text, add_special_tokens=True).ids
        assert s_ids == rec["state_ids"], (rec["id"], "state ids with images")
        pos, delta = rt.mrope_positions(np.asarray(s_ids), grid, pad)
        assert pos.tolist() == rec["mrope_positions_prefix"], (rec["id"], "mrope")
        assert delta == rec["mrope_delta"], rec["id"]


# ───────────────────────────────────────────────── tier 3: end-to-end parity


needs_bundle = pytest.mark.skipif(
    not (MODEL_DIR and (Path(MODEL_DIR) / "decoder_model_merged_q8.onnx").exists() and PARITY_DIR),
    reason="needs the full bundle in DECIDER_MODEL_DIR and DECIDER_PARITY_DIR",
)


@needs_bundle
def test_engine_parity_against_upstream():
    from PIL import Image

    engine = rt.DeciderEngine(MODEL_DIR, threads=max(1, (os.cpu_count() or 2) // 2))
    worst, flips, n = 0.0, 0, 0
    for rec in _records():
        if rec["kind"] == "text":
            answers, _ = engine.evaluate(rec["request"]["state"], rec["request"]["questions"])
        else:
            frames = [Image.open(Path(PARITY_DIR) / "frames" / f) for f in rec["frames"]]
            routing = json.loads((Path(__file__).parent / "routing_questions.json").read_text())
            answers, _ = engine.evaluate(rec["state_text"], routing, frames)
        for case in rec["cases"]:
            ans = answers[case["question"]]
            got = (
                np.array([ans.probabilities[l] for l in case["labels"]])
                if ans.kind != "score"
                else np.array([ans.probabilities[str(i)] for i in range(len(case["labels"]))])
            )
            ref = np.array(case["probs"])
            diff = float(np.abs(got - ref).max())
            worst = max(worst, diff)
            top2 = np.sort(ref)[::-1]
            if not (len(ref) > 1 and top2[0] - top2[1] <= 0.02):
                flips += int(got.argmax() != ref.argmax())
            n += 1
    assert n >= 20
    assert worst <= 0.03, worst
    assert flips == 0
