# Media Lake replacement for upstream's optimization/compatibility.py (not vendored).
#
# Upstream's module (about 39 KB) detects and wraps optional accelerators (Flash and Sage
# attention, FP8/GGUF paths, Apple MPS, a cuDNN Conv3d workaround) and downloads or imports
# them by name. This image runs the DiT with PyTorch's scaled_dot_product_attention only, on a
# CUDA build it pins, so the vendored code needs just the names it imports.
#
# Licensed under the Apache License, Version 2.0, like the code it stands in for.

"""The names the vendored SeedVR2 modules import from upstream's ``compatibility``."""

_NOT_AVAILABLE = (
    "{} is not available in this image: the DiT runs on PyTorch scaled_dot_product_attention "
    "(attention_mode='sdpa')"
)


def _unavailable(name):
    def call(*args, **kwargs):
        raise RuntimeError(_NOT_AVAILABLE.format(name))

    call.__name__ = name
    return call


call_flash_attn_2_varlen = _unavailable("flash_attn_2")
call_flash_attn_3_varlen = _unavailable("flash_attn_3")
call_sage_attn_2_varlen = _unavailable("sageattn_2")
call_sage_attn_3_varlen = _unavailable("sageattn_3")

# Upstream turns this on for PyTorch >= 2.9 with cuDNN >= 9.10.2, where fp16/bf16 Conv3d uses
# three times the memory. The image's PyTorch is the DLC's 2.6, which is not affected; the
# serving code checks that version at start (``serve.py``), so the workaround stays off.
NVIDIA_CONV3D_MEMORY_BUG_WORKAROUND = False
