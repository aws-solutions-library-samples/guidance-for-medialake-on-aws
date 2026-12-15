"""The SeedVR2 one-step super-resolution pipeline over the vendored upstream modules.

This is Media Lake's own, small replacement for upstream's ComfyUI node orchestration
(``core/generation_phases.py`` and its caches, block swapping, device offloading and debug
output). It uses the vendored model code (``seedvr2/``) unchanged and follows the same steps
the upstream phases take, for the configurations this image serves (SeedVR2 3B and 7B, SDPA
attention, one sampling step, classifier-free guidance off):

1. cut the clip into batches of ``4n + 1`` frames with a temporal overlap, repeating reversed
   frames to fill the last batch to ``4n + 1``;
2. resize each batch so the short side is the target (bicubic), pad to a multiple of 16 and
   normalise to [-1, 1];
3. VAE-encode, then run the DiT once (``noise`` plus the encoded frames as the condition, the
   positive text embedding), then VAE-decode;
4. cross-fade the overlap between neighbouring batches, correct colour against the resized
   input (wavelet reconstruction by default) and clamp to [0, 1].

Nothing here reads a file other than the staged ``.safetensors`` checkpoints, and it never
loads a pickle: the text embeddings travel inside the DiT checkpoint as two bf16 tensors.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import seedvr_config as cfg
import torch
from omegaconf import OmegaConf
from safetensors import safe_open
from seedvr2.common.seed import set_seed
from seedvr2.core.infer import VideoDiffusionInfer
from seedvr2.data.image.transforms.divisible_crop import DivisiblePad
from seedvr2.data.image.transforms.na_resize import NaResize
from seedvr2.models.dit_3b.nadit import NaDiT
from seedvr2.models.dit_7b.nadit import NaDiT as NaDiT7B
from seedvr2.models.video_vae_v3.modules.attn_video_vae import VideoAutoencoderKLWrapper
from seedvr2.utils.color_fix import adaptive_instance_normalization, wavelet_reconstruction
from torchvision.transforms import Compose, Lambda, Normalize

COLOR_FIXES = ("wavelet", "adain", "none")

#: Upstream's own defaults: tiles in output pixels, with this overlap.
TILE_SIZE = (512, 512)
TILE_OVERLAP = (64, 64)
#: A padded frame above this many pixels is VAE-encoded and decoded in tiles.
TILE_ABOVE_PIXELS = 768 * 768


class _NullDebug:
    """Upstream's ``Debug`` logger, as a sink: every call is accepted and ignored."""

    def __getattr__(self, name: str) -> Callable[..., None]:
        return lambda *_args, **_kwargs: None


class SeedVRError(RuntimeError):
    """A staged checkpoint does not match the model this image serves."""


def _read_checkpoint(path: str, device: str) -> dict[str, torch.Tensor]:
    """All tensors of one ``.safetensors`` file (never a pickle), on ``device``."""
    if not path.endswith(".safetensors"):
        raise SeedVRError(f"{path} is not a .safetensors file")
    out: dict[str, torch.Tensor] = {}
    with safe_open(path, framework="pt", device=device) as f:
        for key in f.keys():  # noqa: SIM118 - safe_open is not a mapping
            out[key] = f.get_tensor(key)
    return out


DIT_CLASSES = {"dit_3b": NaDiT, "dit_7b": NaDiT7B}


def build_dit(args: dict[str, Any], module: str = "dit_3b") -> torch.nn.Module:
    """An uninitialised DiT; its weights come from the checkpoint with ``assign=True``."""
    with torch.device("meta"):
        model = DIT_CLASSES[module](**args)
    model.requires_grad_(False)
    return model


def build_vae(args: dict[str, Any]) -> VideoAutoencoderKLWrapper:
    with torch.device("meta"):
        model = VideoAutoencoderKLWrapper(**args)
    model.requires_grad_(False)
    return model


def materialize_meta_buffers(model: torch.nn.Module, device: str) -> int:
    """Give every buffer still on the meta device a zero tensor on ``device``.

    A model built on ``meta`` and loaded with ``assign=True`` keeps its non-persistent buffers
    (the rotary-embedding frequency cache and a dummy scalar) on ``meta``: they are not in the
    checkpoint. Upstream zero-fills them the same way (``initialize_meta_buffers``); the cache
    is refilled when it is first used.
    """
    count = 0
    for name, buffer in list(model.named_buffers()):
        if buffer.device.type != "meta":
            continue
        owner_path, _, leaf = name.rpartition(".")
        owner = model.get_submodule(owner_path) if owner_path else model
        owner.register_buffer(leaf, torch.zeros_like(buffer, device=device), persistent=False)
        count += 1
    return count


def stabilize_rope(model: torch.nn.Module, device_type: str) -> int:
    """Retry a failing rotary-frequency computation with autocast off.

    The rotary-embedding library concatenates frequency tables of mixed precision, which an
    autocast region can refuse (``prioritize`` errors). Upstream wraps every ``get_axial_freqs``
    in its ``CompatibleDiT`` so that, on an exception only, it clears the cache and calls the
    original with autocast disabled (``call_rope_with_stability``). Same behaviour here.
    """
    count = 0
    for name, module in model.named_modules():
        if "rope" not in name.lower() or not hasattr(module, "get_axial_freqs"):
            continue
        original = module.get_axial_freqs

        def stable(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
            try:
                return _original(*args, **kwargs)
            except Exception:  # noqa: BLE001 - upstream's behaviour: any failure, retried once
                if hasattr(_original, "cache_clear"):
                    _original.cache_clear()
                with torch.autocast(device_type, enabled=False):
                    return _original(*args, **kwargs)

        module.get_axial_freqs = stable
        count += 1
    return count


def load_text_embeds(state: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
    """Take the two text-embedding tensors out of the DiT state (they are not DiT weights)."""
    out = {}
    for name, key in cfg.TEXT_EMBED_KEYS.items():
        tensor = state.pop(key, None)
        want = cfg.TEXT_EMBED_SHAPES[key]
        if tensor is None or tuple(tensor.shape) != want:
            raise SeedVRError(f"the DiT checkpoint has no {key} tensor of shape {want}")
        out[name] = tensor
    return out


class Engine:
    """The loaded models and the sampling configuration (one GPU, one job at a time)."""

    def __init__(
        self,
        dit: torch.nn.Module,
        vae: torch.nn.Module,
        text: dict[str, torch.Tensor],
        *,
        device: str,
        compute_dtype: torch.dtype,
        runner_config: dict[str, Any] | None = None,
    ) -> None:
        self.device = torch.device(device)
        self.compute_dtype = compute_dtype
        self.text = {k: v.to(self.device, compute_dtype) for k, v in text.items()}
        runner = VideoDiffusionInfer(
            OmegaConf.create(runner_config or cfg.RUNNER_CONFIG), _NullDebug()
        )
        runner.dit, runner.vae = dit, vae
        # The vendored tiled VAE encode/decode reads ``self.debug`` (truthy -> it logs and appends
        # tile boundaries). None turns that off; without it any frame past TILE_ABOVE_PIXELS
        # (720p and 1080p upscales) failed with "'VideoAutoencoderKLWrapper' ... no attribute 'debug'".
        vae.debug = None
        runner.configure_diffusion(device=self.device, dtype=compute_dtype)
        self.runner = runner

    @classmethod
    def load(
        cls,
        model_dir: str,
        device: str = "cuda",
        compute_dtype: torch.dtype = torch.bfloat16,
        variant: cfg.Variant = cfg.VARIANTS["3b"],
    ):
        """Build the models and load both checkpoints strictly (every key, every shape)."""
        dit_state = _read_checkpoint(f"{model_dir}/{variant.dit_file}", device)
        text = load_text_embeds(dit_state)
        dit = build_dit(variant.dit_args, variant.dit_module)
        # Weights stay fp16 as stored; the forward runs under bf16 autocast, as upstream does.
        dit.load_state_dict(dit_state, strict=True, assign=True)
        materialize_meta_buffers(dit, device)
        stabilize_rope(dit, torch.device(device).type)
        del dit_state
        vae_state = _read_checkpoint(f"{model_dir}/{cfg.VAE_FILE}", device)
        vae = build_vae(cfg.VAE_ARGS)
        vae.load_state_dict(
            {k: v.to(compute_dtype) if v.is_floating_point() else v for k, v in vae_state.items()},
            strict=True,
            assign=True,
        )
        materialize_meta_buffers(vae, device)
        del vae_state
        return cls(dit.eval(), vae.eval(), text, device=device, compute_dtype=compute_dtype)._tuned()

    def _tuned(self) -> Engine:
        """Apply the upstream VAE settings (temporal slicing and convolution memory limits)."""
        vae = self.runner.vae
        conf = self.runner.config.vae
        if hasattr(vae, "set_causal_slicing"):
            vae.set_causal_slicing(**conf.slicing)
        if hasattr(vae, "set_memory_limit"):
            vae.set_memory_limit(**conf.memory_limit)
        return self

    # ------------------------------------------------------------------ pipeline

    def _transform(self, resolution: int, max_resolution: int) -> Compose:
        return Compose(
            [
                NaResize(
                    resolution=resolution,
                    mode="side",
                    downsample_only=False,
                    max_resolution=max_resolution,
                ),
                Lambda(lambda x: torch.clamp(x, 0.0, 1.0)),
                DivisiblePad((16, 16)),
                Normalize(0.5, 0.5),
                Lambda(lambda x: x.permute(1, 0, 2, 3)),  # t c h w -> c t h w
            ]
        )

    @staticmethod
    def target_size(height: int, width: int, resolution: int, max_resolution: int) -> tuple[int, int]:
        """The ``(height, width)`` the clip is upscaled to, rounded down to even numbers.

        Upstream's ``SideResize`` scales the short side to ``resolution`` (the long side is
        capped at ``max_resolution`` when set); H.264 needs even sides.
        """
        scale = resolution / min(height, width)
        h, w = round(height * scale), round(width * scale)
        if max_resolution and max(h, w) > max_resolution:
            shrink = max_resolution / max(h, w)
            h, w = round(h * shrink), round(w * shrink)
        return (h // 2) * 2, (w // 2) * 2

    @staticmethod
    def pad_4n1(video: torch.Tensor) -> torch.Tensor:
        """Repeat reversed frames until ``T % 4 == 1`` (upstream's ``pad_video_temporal``)."""
        t = video.size(0)
        if t % 4 == 1:
            return video
        count = ((t - 1) // 4 + 1) * 4 + 1 - t
        if count >= t:
            last = video[-1:]
            repeated = last.repeat(count - t + 1, 1, 1, 1)
            reversed_frames = video[1:].flip(0) if t > 1 else last[:0]
            return torch.cat([video, reversed_frames, repeated], dim=0)
        return torch.cat([video, video[-count - 1 : -1].flip(0)], dim=0)

    @staticmethod
    def blend(prev_tail: torch.Tensor, cur_head: torch.Tensor, overlap: int) -> torch.Tensor:
        """Cross-fade two overlapping runs of frames (upstream's Hann-window blend)."""
        dtype, device = prev_tail.dtype, prev_tail.device
        if overlap >= 3:
            t = torch.linspace(0.0, 1.0, steps=overlap, device=device, dtype=dtype)
            u = ((t - 1.0 / 3.0) / (2.0 / 3.0 - 1.0 / 3.0)).clamp(0.0, 1.0)
            w_prev = 0.5 + 0.5 * torch.cos(torch.pi * u)
        else:
            w_prev = torch.linspace(1.0, 0.0, steps=overlap, device=device, dtype=dtype)
        w_prev = w_prev.view(overlap, 1, 1, 1)
        return prev_tail * w_prev + cur_head * (1.0 - w_prev)

    def _encode(self, video: torch.Tensor, tiled: bool) -> torch.Tensor:
        runner = self.runner
        runner.encode_tiled = runner.decode_tiled = tiled
        runner.encode_tile_size = runner.decode_tile_size = TILE_SIZE
        runner.encode_tile_overlap = runner.decode_tile_overlap = TILE_OVERLAP
        return runner.vae_encode([video])[0]

    @torch.no_grad()
    def _restore_batch(
        self,
        video: torch.Tensor,
        *,
        transform: Compose,
        seed: int,
        tiled: bool,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """One batch: ``video`` is ``[T, C, H, W]`` in [0, 1] on the device, ``T % 4 == 1``.

        Returns ``(restored, reference)``, both ``[T, C, H, W]`` in [-1, 1] at the padded
        target size: the model's output and the resized input it is colour-matched to.
        """
        runner = self.runner
        reference = transform(video)  # c t h w, [-1, 1]
        latent = self._encode(reference.to(self.compute_dtype), tiled)
        set_seed(seed)
        noise = torch.randn_like(latent, dtype=self.compute_dtype)
        condition = runner.get_condition(noise, task="sr", latent_blur=latent)
        dit_dtype = next(runner.dit.parameters()).dtype
        text = {"texts_pos": [self.text["pos"]], "texts_neg": [self.text["neg"]]}
        with torch.autocast(self.device.type, self.compute_dtype, enabled=dit_dtype != self.compute_dtype):
            upscaled = runner.inference(noises=[noise], conditions=[condition], **text)
        del noise, condition, latent
        runner.encode_tiled = runner.decode_tiled = tiled
        sample = runner.vae_decode([upscaled[0]])[0]  # c t h w; c h w for a single frame
        if sample.ndim == 3:
            sample = sample.unsqueeze(1)
        restored = sample.permute(1, 0, 2, 3)  # t c h w
        return restored, reference.permute(1, 0, 2, 3)

    def _finalize(
        self, restored: torch.Tensor, reference: torch.Tensor, color_fix: str
    ) -> np.ndarray:
        """Colour-correct, clamp and convert ``[T, C, H, W]`` in [-1, 1] to ``[T, H, W, 3]`` uint8."""
        if color_fix == "wavelet":
            restored = wavelet_reconstruction(restored, reference.to(restored.dtype), _NullDebug())
        elif color_fix == "adain":
            restored = adaptive_instance_normalization(restored, reference.to(restored.dtype))
        out = restored.float().clamp(-1, 1).mul(0.5).add(0.5).clamp(0, 1)
        out = out.permute(0, 2, 3, 1).mul(255.0).round().to(torch.uint8)
        return out.cpu().numpy()

    @torch.no_grad()
    def upscale(
        self,
        frames: np.ndarray,
        *,
        resolution: int,
        max_resolution: int = 0,
        seed: int = 42,
        batch_frames: int = 5,
        overlap: int = 2,
        color_fix: str = "wavelet",
        progress: Callable[[int, int], None] | None = None,
    ) -> Iterator[np.ndarray]:
        """Yield the upscaled clip as uint8 ``[t, H, W, 3]`` chunks, in order, every frame once.

        ``frames`` is ``[T, H, W, 3]`` uint8. ``batch_frames`` must be ``4n + 1``; the overlap
        is cross-faded and dropped from the head of every batch after the first.
        """
        if color_fix not in COLOR_FIXES:
            raise ValueError(f"color_fix must be one of {COLOR_FIXES}")
        if batch_frames % 4 != 1:
            raise ValueError("batch_frames must be 4n + 1")
        total = int(frames.shape[0])
        if total == 0:
            raise ValueError("no frames")
        overlap = overlap if 0 < overlap < batch_frames else 0
        step = batch_frames - overlap
        height, width = frames.shape[1:3]
        true_h, true_w = self.target_size(height, width, resolution, max_resolution)
        transform = self._transform(resolution, max_resolution)
        padded = true_h * true_w
        tiled = padded > TILE_ABOVE_PIXELS

        starts = []
        for start in range(0, total, step):
            end = min(start + batch_frames, total)
            if start > 0 and end - start <= overlap:
                break
            starts.append((start, end))

        pending: tuple[torch.Tensor, torch.Tensor] | None = None
        for index, (start, end) in enumerate(starts):
            clip = torch.from_numpy(np.ascontiguousarray(frames[start:end])).to(self.device)
            original = clip.shape[0]
            video = clip.permute(0, 3, 1, 2).to(self.compute_dtype).div(255.0)
            video = self.pad_4n1(video)
            restored, reference = self._restore_batch(
                video, transform=transform, seed=seed, tiled=tiled
            )
            restored = restored[:original, :, :true_h, :true_w]
            reference = reference[:original, :, :true_h, :true_w]
            if pending is not None and overlap:
                size = min(overlap, pending[0].size(0), restored.size(0))
                pending[0][-size:] = self.blend(pending[0][-size:], restored[:size], size)
                restored, reference = restored[size:], reference[size:]
            if pending is not None:
                yield self._finalize(*pending, color_fix)
            pending = (restored, reference)
            if progress:
                progress(index + 1, len(starts))
        if pending is not None:
            yield self._finalize(*pending, color_fix)


__all__ = ["Engine", "SeedVRError"]
