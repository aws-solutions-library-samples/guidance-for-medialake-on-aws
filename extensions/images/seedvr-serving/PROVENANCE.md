# SeedVR2 weights: provenance

Checked on 2026-12-11 with `scripts/model_runtime/verify_seedvr2_weights.py`.

| File served | Repository at commit | SHA-256 |
|---|---|---|
| `diffusion_models/seedvr2_3b_fp16.safetensors` (6,784,268,336 B) | `Comfy-Org/SeedVR2` @ `a31b4bb015e3c4c5e0f518cfbe071c808e3929ce` | `98669fd2c06df5eca88baf68cd5c478775c8e61fc110e598c52b350145ea2660` |
| `vae/ema_vae_fp16.safetensors` (501,324,814 B) | same | `20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1` |

| `diffusion_models/seedvr2_7b_fp16.safetensors` (16,480,583,960 B) | same | `2742ca6fee63bc5cc1773f426dd4b07b78cad27f51c9ea5cd42b035e6b592252` |
| `diffusion_models/seedvr2_7b_sharp_fp16.safetensors` (16,480,583,960 B) | same | `70823bca54b9c24eeb56e1c452697c7c2a430867e58db0e376c6e260f3a4489d` |

The 7B hashes are the Hub's LFS SHA-256 for the pinned commit (the 16 GB files were not downloaded).
Reference: `ByteDance-Seed/SeedVR2-3B` @ `37255ff8cccfb01071b87f635a5948ca8d53117c` (Apache-2.0).

Results:

- All 635 DiT tensors: the official float32 `seedvr2_ema_3b.pth` tensor cast to float16 equals the
  served tensor (`torch.equal`), zero differences. The two files have identical key sets.
- `positive_conditioning` (58 x 5120, bf16) equals the official `pos_emb.pt`; `negative_conditioning`
  (64 x 5120, bf16) equals `neg_emb.pt`. The embeddings therefore ride inside the DiT safetensors and
  the two pickles are never loaded or staged.
- All 250 VAE tensors: the official `ema_vae.pth` cast to float16 equals the served tensor.
- The VAE has the same SHA-256 as the independent copy in `numz/SeedVR2_comfyUI` @
  `09ced71023636e9bc8cdf9cdecfb2625d1e691e8`. That repository's 3B DiT file is not bit-equal to the official cast in 603 of its 635 tensors
  (the cause was not examined) and is not used.
- Strict loading: the model class built from `seedvr_config.py` has exactly the 635 DiT keys and
  250 VAE keys of the files, with equal shapes.

The comparison loads the official pickles with `torch.load(..., weights_only=True)` in an offline
review step on a workstation. Nothing at deploy or run time loads a pickle.

## SeedVR2 7B and 7B sharp

Checked on 2026-12-11 from the files' safetensors headers (HTTP range requests, no 16 GB download):

- Both files have the same 1,130 header entries: 1,128 tensors plus the two text embeddings
  (`positive_conditioning` 58 x 5120 and `negative_conditioning` 64 x 5120, bf16, as in the 3B file).
- The 7B network built from `seedvr_config.py` (`DIT_ARGS_7B`, vendored `dit_7b`) has exactly those
  tensor names and shapes, and the file size equals its tensors at two bytes each plus the embeddings
  plus the header (`tests/test_pipeline.py::test_the_7b_network_is_the_size_of_the_7b_checkpoints`).
- **Not done:** a tensor-by-tensor comparison with the official float32 `ByteDance-Seed/SeedVR2-7B`
  checkpoint, as was done for the 3B. The 7B and sharp DiTs are trusted on the Comfy-Org repack, the
  Hub's hashes above and the structural match. `verify_seedvr2_weights.py` records the 7B hashes
  and fails if the files at the pinned commit differ.
