# Media Lake replacement for upstream's optimization/memory_manager.py (not vendored).
#
# Upstream's module (about 48 KB) manages offload devices, model caches, tensor lifetimes and
# platform memory probes for a ComfyUI node. The vendored modules use two of its functions;
# this file keeps those two with the same behaviour and nothing else.
#
# Licensed under the Apache License, Version 2.0, like the code it stands in for.

"""The names the vendored SeedVR2 modules import from upstream's ``memory_manager``."""

import gc

import torch


def is_mps_available() -> bool:
    """Apple Metal is never the device here; the container refuses to start without CUDA."""
    return hasattr(torch.backends, "mps") and torch.backends.mps.is_available()


def retry_on_oom(func, *args, debug=None, operation_name="operation", **kwargs):
    """Run ``func``; on a CUDA out-of-memory error free the cache and run it once more."""
    try:
        return func(*args, **kwargs)
    except (torch.cuda.OutOfMemoryError, RuntimeError) as exc:
        if not any(m in str(exc).lower() for m in ("out of memory", "allocation on device")):
            raise
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        return func(*args, **kwargs)
