"""The pipeline over the vendored model code, on tiny random weights (CPU, PyTorch required).

What these exist to catch without a GPU: the vendored modules and the pipeline agreeing on
shapes (every input frame comes back once, at the planned size), the batching, padding and
blending rules, and the checkpoint loader refusing a mismatched file. The real 3B weights were
run through the same code on CPU on 2026-12-11 (see the image README); that run is not repeated
in CI because the checkpoint is 6.8 GB.

Skipped where PyTorch, torchvision, diffusers or rotary-embedding-torch are not installed.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import numpy as np
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("torchvision")
pytest.importorskip("diffusers")
pytest.importorskip("rotary_embedding_torch")
pytest.importorskip("omegaconf")

HERE = pathlib.Path(__file__).resolve().parent
SRC_DIR = HERE.parent / "src"
sys.path.insert(0, str(SRC_DIR))

import seedvr_config as cfg  # noqa: E402
import seedvr_pipeline as P  # noqa: E402


def _serve():
    spec = importlib.util.spec_from_file_location("seedvr_serve_for_pipeline", SRC_DIR / "serve.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _engine(variant: str = "3b") -> P.Engine:
    torch.manual_seed(0)
    chosen = cfg.VARIANTS[variant]
    dit_args = {
        **chosen.dit_args,
        "vid_dim": 64, "txt_dim": 64, "txt_in_dim": 48, "emb_dim": 6 * 64, "heads": 2,
        "head_dim": 32, "num_layers": 2,
        "block_type": 2 * ["mmdit_sr"], "window": 2 * [(4, 3, 3)],
        "window_method": ["720pwin_by_size_bysize", "720pswin_by_size_bysize"],
    }
    if chosen.dit_module == "dit_3b":
        dit_args.update(rope_dim=32, mm_layers=1)
    vae_args = {**cfg.VAE_ARGS, "block_out_channels": [16, 16, 16, 16], "norm_num_groups": 4}
    dit = P.DIT_CLASSES[chosen.dit_module](**dit_args).eval().requires_grad_(False)
    vae = P.VideoAutoencoderKLWrapper(**vae_args).eval().requires_grad_(False)
    text = {"pos": torch.randn(5, 48), "neg": torch.randn(6, 48)}
    return P.Engine(dit, vae, text, device="cpu", compute_dtype=torch.float32)._tuned()


@pytest.fixture(scope="module")
def engine() -> P.Engine:
    return _engine()


def _clip(frames: int, h: int = 24, w: int = 32) -> np.ndarray:
    return (np.random.default_rng(1).random((frames, h, w, 3)) * 255).astype(np.uint8)


@pytest.mark.parametrize("frames", [1, 2, 5, 6, 7, 9, 12])
def test_every_input_frame_comes_back_once_at_the_planned_size(engine, frames) -> None:
    chunks = list(engine.upscale(_clip(frames), resolution=48, batch_frames=5, overlap=2))
    assert sum(c.shape[0] for c in chunks) == frames
    assert all(c.shape[1:] == (48, 64, 3) and c.dtype == np.uint8 for c in chunks)


def test_a_frame_past_the_tile_threshold_upscales_through_the_tiled_vae(engine, monkeypatch) -> None:
    """720p and 1080p take the tiled VAE path; it failed on a missing ``vae.debug``."""
    assert engine.runner.vae.debug is None
    monkeypatch.setattr(P, "TILE_ABOVE_PIXELS", 1)
    chunks = list(engine.upscale(_clip(5), resolution=48, batch_frames=5, overlap=0))
    assert sum(c.shape[0] for c in chunks) == 5


def test_a_single_image_uses_one_frame_batches(engine) -> None:
    (chunk,) = engine.upscale(_clip(1), resolution=48, batch_frames=1, overlap=0)
    assert chunk.shape == (1, 48, 64, 3)


@pytest.mark.parametrize("fix", ["wavelet", "adain", "none"])
def test_every_colour_fix_runs(engine, fix) -> None:
    (chunk,) = engine.upscale(_clip(5), resolution=48, batch_frames=5, overlap=0, color_fix=fix)
    assert chunk.shape == (5, 48, 64, 3)


def test_the_same_seed_gives_the_same_pixels(engine) -> None:
    a = np.concatenate(list(engine.upscale(_clip(5), resolution=48, seed=3, overlap=0)))
    b = np.concatenate(list(engine.upscale(_clip(5), resolution=48, seed=3, overlap=0)))
    assert np.array_equal(a, b)


def test_bad_arguments_are_refused(engine) -> None:
    with pytest.raises(ValueError, match="4n"):
        list(engine.upscale(_clip(4), resolution=48, batch_frames=4))
    with pytest.raises(ValueError, match="color_fix"):
        list(engine.upscale(_clip(5), resolution=48, color_fix="x"))
    with pytest.raises(ValueError, match="no frames"):
        list(engine.upscale(_clip(0), resolution=48))


def test_padding_fills_to_4n_plus_1_with_reversed_frames() -> None:
    video = torch.arange(6, dtype=torch.float32).view(6, 1, 1, 1)
    assert P.Engine.pad_4n1(video).flatten().tolist() == [0, 1, 2, 3, 4, 5, 4, 3, 2]
    assert P.Engine.pad_4n1(video[:5]).shape[0] == 5
    one = P.Engine.pad_4n1(video[:2])
    assert one.shape[0] == 5 and one.flatten().tolist() == [0, 1, 1, 1, 1]
    assert P.Engine.pad_4n1(video[:1]).shape[0] == 1


def test_the_blend_goes_from_the_previous_batch_to_the_current_one() -> None:
    prev, cur = torch.zeros(4, 1, 1, 1), torch.ones(4, 1, 1, 1)
    w = P.Engine.blend(prev, cur, 4).flatten()
    assert w[0] == 0.0 and w[-1] == 1.0 and bool((w[1:] >= w[:-1]).all())
    two = P.Engine.blend(torch.zeros(2, 1, 1, 1), torch.ones(2, 1, 1, 1), 2).flatten()
    assert two.tolist() == [0.0, 1.0]


def test_the_planned_size_equals_the_servers_check() -> None:
    serve = _serve()
    for h, w, res, cap in [(540, 960, 1080, 0), (333, 501, 512, 0), (540, 960, 1080, 1600), (960, 540, 720, 0)]:
        req = {"resolution": res, "scale": None, "max_resolution": cap}
        _, oh, ow = serve.plan_target(req, h, w, 1)
        assert (oh, ow) == P.Engine.target_size(h, w, res, cap)


def test_batches_are_counted_like_the_loop_runs_them() -> None:
    for total in range(1, 30):
        starts = []
        step = 3
        for start in range(0, total, step):
            if start > 0 and min(start + 5, total) - start <= 2:
                break
            starts.append(start)
        assert cfg.estimated_batches(total, 5, 2) == max(len(starts), 1)


def test_meta_buffers_are_zero_filled_and_text_embeddings_are_taken_out() -> None:
    model = torch.nn.Module()
    with torch.device("meta"):
        model.register_buffer("cache", torch.ones(3), persistent=False)
        sub = torch.nn.Module()
        sub.register_buffer("freqs", torch.ones(2), persistent=False)
        model.sub = sub
    assert P.materialize_meta_buffers(model, "cpu") == 2
    assert model.cache.device.type == "cpu" and model.sub.freqs.sum() == 0
    good = {
        "positive_conditioning": torch.zeros(58, 5120),
        "negative_conditioning": torch.zeros(64, 5120),
        "other": torch.zeros(1),
    }
    out = P.load_text_embeds(good)
    assert sorted(good) == ["other"] and sorted(out) == ["neg", "pos"]
    with pytest.raises(P.SeedVRError):
        P.load_text_embeds({"positive_conditioning": torch.zeros(3, 5120)})


def test_only_safetensors_files_are_read() -> None:
    with pytest.raises(P.SeedVRError, match="safetensors"):
        P._read_checkpoint("/x/model.pth", "cpu")


def test_the_7b_network_runs_through_the_same_pipeline() -> None:
    """The 7B class (``dit_7b``) takes the same batches and gives the same shapes as the 3B."""
    engine = _engine("7b")
    assert type(engine.runner.dit).__module__.endswith("dit_7b.nadit")
    chunks = list(engine.upscale(_clip(7), resolution=48, batch_frames=5, overlap=2))
    assert sum(c.shape[0] for c in chunks) == 7
    assert all(c.shape[1:] == (48, 64, 3) for c in chunks)


def test_the_7b_network_is_the_size_of_the_7b_checkpoints() -> None:
    """Built on ``meta`` from ``DIT_ARGS_7B``, its tensors fill the Comfy-Org file to the byte.

    ``seedvr2_7b_fp16.safetensors`` (and the sharp one) is 16,480,583,960 bytes: an 8-byte length,
    a 118,208-byte JSON header, every tensor at two bytes, and the two text embeddings
    (58 + 64 rows of 5120, bf16). Read from the file's header on 2026-12-11, whose 1,128 tensor
    names and shapes match this network's state dict exactly.
    """
    for name in ("7b", "7b-sharp"):
        variant = cfg.VARIANTS[name]
        model = P.build_dit(variant.dit_args, variant.dit_module)
        tensors = sum(t.numel() for t in model.state_dict().values())
        assert tensors * 2 + (58 + 64) * 5120 * 2 + 8 + 118208 == 16_480_583_960
        assert len(model.state_dict()) == 1128
