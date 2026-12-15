"""The SeedVR2 3B and 7B model and sampler settings, as plain Python.

Upstream keeps these in YAML files (``configs_3b/main.yaml``, ``configs_7b/main.yaml`` and
``src/models/video_vae_v3/s8_c16_t4_inflation_sd3.yaml``) and builds the objects by importing
the class named in the file (``__object__: path``) with ``${eval:...}`` expressions inside. This
image instantiates the classes directly from the values below, so no config file chooses what
code runs and nothing is evaluated. The values are copied from the files at the pinned upstream
commit; a test loads the vendored copies and fails if any value differs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: ``NaDiT(**DIT_ARGS_3B)``: ``dit.model`` of ``configs_3b/main.yaml`` with its ``eval`` expressions
#: evaluated (``6 * vid_dim``, 32 x the block type, 32 x the window, 16 x the window methods).
DIT_ARGS_3B = {
    "vid_in_channels": 33,
    "vid_out_channels": 16,
    "vid_dim": 2560,
    "vid_out_norm": "fusedrms",
    "txt_in_dim": 5120,
    "txt_in_norm": "fusedln",
    "txt_dim": 2560,
    "emb_dim": 6 * 2560,
    "heads": 20,
    "head_dim": 128,
    "expand_ratio": 4,
    "norm": "fusedrms",
    "norm_eps": 1.0e-05,
    "ada": "single",
    "qk_bias": False,
    "qk_norm": "fusedrms",
    "patch_size": [1, 2, 2],
    "num_layers": 32,
    "mm_layers": 10,
    "mlp_type": "swiglu",
    "msa_type": "None",  # the YAML's own string, as upstream passes it
    "block_type": 32 * ["mmdit_sr"],
    "window": 32 * [(4, 3, 3)],
    "window_method": 16 * ["720pwin_by_size_bysize", "720pswin_by_size_bysize"],
    "rope_type": "mmrope3d",
    "rope_dim": 128,
}

#: ``NaDiT(**DIT_ARGS_7B)`` (the ``dit_7b`` class): ``dit.model`` of ``configs_7b/main.yaml``,
#: evaluated the same way. The 7B has no ``vid_out_norm``, ``txt_in_norm``, ``mm_layers``,
#: ``msa_type`` or ``rope_*`` keys (its blocks take the rotary embedding from ``qk_rope``).
DIT_ARGS_7B = {
    "vid_in_channels": 33,
    "vid_out_channels": 16,
    "vid_dim": 3072,
    "txt_in_dim": 5120,
    "txt_dim": 3072,
    "emb_dim": 6 * 3072,
    "heads": 24,
    "head_dim": 128,
    "expand_ratio": 4,
    "norm": "fusedrms",
    "norm_eps": 1e-05,
    "ada": "single",
    "qk_bias": False,
    "qk_rope": True,
    "qk_norm": "fusedrms",
    "patch_size": [1, 2, 2],
    "num_layers": 36,
    "shared_mlp": False,
    "shared_qkv": False,
    "mlp_type": "normal",
    "block_type": 36 * ["mmdit_sr"],
    "window": 36 * [(4, 3, 3)],
    "window_method": 18 * ["720pwin_by_size_bysize", "720pswin_by_size_bysize"],
}

#: ``VideoAutoencoderKLWrapper(**VAE_ARGS)``: ``s8_c16_t4_inflation_sd3.yaml`` plus the
#: ``vae.model`` keys of ``main.yaml`` (``freeze_encoder``; ``gradient_checkpoint`` is a
#: training feature and stays off).
VAE_ARGS = {
    "act_fn": "silu",
    "block_out_channels": [128, 256, 512, 512],
    "down_block_types": ["DownEncoderBlock3D"] * 4,
    "in_channels": 3,
    "latent_channels": 16,
    "layers_per_block": 2,
    "norm_num_groups": 32,
    "out_channels": 3,
    "slicing_sample_min_size": 4,
    "temporal_scale_num": 2,
    "inflation_mode": "pad",
    "up_block_types": ["UpDecoderBlock3D"] * 4,
    "spatial_downsample_factor": 8,
    "temporal_downsample_factor": 4,
    "use_quant_conv": False,
    "use_post_quant_conv": False,
    "freeze_encoder": False,
}

#: The ``VideoDiffusionInfer`` configuration (``vae``, ``diffusion``) after the one-step SR
#: overrides the upstream pipeline applies: ``cfg.scale=1``, ``cfg.rescale=0``, one sampling step.
RUNNER_CONFIG = {
    "vae": {
        "model": {"temporal_downsample_factor": 4, "spatial_downsample_factor": 8},
        "scaling_factor": 0.9152,
        "grouping": False,
        "dtype": "float16",
        "slicing": {"split_size": 4, "memory_device": "same"},
        "memory_limit": {"conv_max_mem": 0.5, "norm_max_mem": 0.5},
    },
    "diffusion": {
        "schedule": {"type": "lerp", "T": 1000.0},
        "sampler": {"type": "euler", "prediction_type": "v_lerp"},
        "timesteps": {
            "training": {"type": "logitnormal", "loc": 0.0, "scale": 1.0},
            "sampling": {"type": "uniform_trailing", "steps": 1},
            "transform": True,
        },
        "cfg": {"scale": 1.0, "rescale": 0.0},
    },
}

#: The checkpoint's two conditioning tensors (the ``pos_emb.pt`` and ``neg_emb.pt`` text
#: embeddings of the official repository, stored as bf16 tensors in the Comfy-Org file).
TEXT_EMBED_KEYS = {"pos": "positive_conditioning", "neg": "negative_conditioning"}
TEXT_EMBED_SHAPES = {"positive_conditioning": (58, 5120), "negative_conditioning": (64, 5120)}

#: The VAE checkpoint every variant shares.
VAE_FILE = "vae/ema_vae_fp16.safetensors"


@dataclass(frozen=True)
class Variant:
    """One DiT checkpoint this image can serve."""

    name: str  # the catalog variant
    model: str  # ``model`` in result.json
    dit_file: str  # the repository's own path
    dit_module: str  # the vendored package of the DiT class: "dit_3b" or "dit_7b"
    dit_args: dict[str, Any]

    @property
    def files(self) -> frozenset[str]:
        """The two files a bundle of this variant holds, and nothing else."""
        return frozenset({self.dit_file, VAE_FILE})


VARIANTS = {
    v.name: v
    for v in (
        Variant("3b", "seedvr2-3b", "diffusion_models/seedvr2_3b_fp16.safetensors", "dit_3b", DIT_ARGS_3B),
        Variant("7b", "seedvr2-7b", "diffusion_models/seedvr2_7b_fp16.safetensors", "dit_7b", DIT_ARGS_7B),
        # The sharp 7B is a second fine-tune of the same network: same code, other weights.
        Variant(
            "7b-sharp", "seedvr2-7b-sharp", "diffusion_models/seedvr2_7b_sharp_fp16.safetensors",
            "dit_7b", DIT_ARGS_7B,
        ),
    )
}


def variant_for_files(files: set[str] | frozenset[str]) -> Variant | None:
    """The variant whose two files are exactly ``files``, or ``None``."""
    return next((v for v in VARIANTS.values() if v.files == frozenset(files)), None)


def estimated_batches(total_frames: int, batch_frames: int, overlap: int) -> int:
    """How many DiT batches a clip takes (the same loop as :meth:`Engine.upscale`)."""
    overlap = overlap if 0 < overlap < batch_frames else 0
    step = batch_frames - overlap
    count = 0
    for start in range(0, total_frames, step):
        if start > 0 and min(start + batch_frames, total_frames) - start <= overlap:
            break
        count += 1
    return max(count, 1)
