"""Check that the SeedVR2 3B checkpoints Media Lake serves are ByteDance's, bit for bit.

    python3 scripts/model_runtime/verify_seedvr2_weights.py <scratch dir>

An OFFLINE reviewer tool (it needs PyTorch and safetensors, downloads about 21 GB into the
scratch directory, and loads the official ``.pth``/``.pt`` pickles with ``weights_only=True``,
which unpickles tensors and nothing else). It is never part of the image or a deployment.

It compares the files the catalog installs (``Comfy-Org/SeedVR2``) with the official
``ByteDance-Seed/SeedVR2-3B`` repository, both at the commits the catalog pins:

* every one of the 635 DiT tensors equals the official float32 tensor cast to float16
  (``torch.equal``), so the repack changed precision and nothing else;
* ``positive_conditioning`` and ``negative_conditioning`` stored in the DiT file equal the
  official ``pos_emb.pt`` and ``neg_emb.pt`` (bf16, the same values), which is why the image
  never loads those two pickles;
* every one of the 250 VAE tensors equals the official float32 ``ema_vae.pth`` cast to float16;
* the VAE file has the same SHA-256 as the independent copy in ``numz/SeedVR2_comfyUI``.

The 7B DiTs (``seedvr2_7b_fp16`` and ``seedvr2_7b_sharp_fp16``) get a smaller check: their size
and SHA-256 at the pinned commit must equal ``PINNED_7B``, as the Hub lists them (``--7b-hashes``
runs only this check, with no download). A tensor-by-tensor comparison with
``ByteDance-Seed/SeedVR2-7B`` is not done (33 GB of float32).

Exit status 0 only if every check passes. Record the printed SHA-256 values in the catalog entry.
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

OFFICIAL = ("ByteDance-Seed/SeedVR2-3B", "37255ff8cccfb01071b87f635a5948ca8d53117c")
COMFY = ("Comfy-Org/SeedVR2", "a31b4bb015e3c4c5e0f518cfbe071c808e3929ce")
NUMZ = ("numz/SeedVR2_comfyUI", "09ced71023636e9bc8cdf9cdecfb2625d1e691e8")

#: The 7B files at the pinned Comfy-Org commit: path -> (size in bytes, SHA-256).
PINNED_7B = {
    "diffusion_models/seedvr2_7b_fp16.safetensors": (
        16480583960,
        "2742ca6fee63bc5cc1773f426dd4b07b78cad27f51c9ea5cd42b035e6b592252",
    ),
    "diffusion_models/seedvr2_7b_sharp_fp16.safetensors": (
        16480583960,
        "70823bca54b9c24eeb56e1c452697c7c2a430867e58db0e376c6e260f3a4489d",
    ),
}

#: (scratch name, repo, path in the repo)
FILES = (
    ("official_3b.pth", OFFICIAL, "seedvr2_ema_3b.pth"),
    ("official_vae.pth", OFFICIAL, "ema_vae.pth"),
    ("pos_emb.pt", OFFICIAL, "pos_emb.pt"),
    ("neg_emb.pt", OFFICIAL, "neg_emb.pt"),
    ("comfy_3b_fp16.safetensors", COMFY, "diffusion_models/seedvr2_3b_fp16.safetensors"),
    ("comfy_vae.safetensors", COMFY, "vae/ema_vae_fp16.safetensors"),
    ("numz_vae.safetensors", NUMZ, "ema_vae_fp16.safetensors"),
)


def fetch(scratch: Path) -> None:
    for name, (repo, rev), path in FILES:
        target = scratch / name
        if target.exists():
            continue
        url = f"https://huggingface.co/{repo}/resolve/{rev}/{path}"
        print("downloading", url, flush=True)
        urllib.request.urlretrieve(url, target)  # noqa: S310 - fixed https URLs above


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 24), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_7b_hashes() -> list[str]:
    """Compare the Hub's listing of the 7B files with ``PINNED_7B`` (no file is downloaded)."""
    import json  # noqa: PLC0415

    repo, rev = COMFY
    body = json.dumps({"paths": list(PINNED_7B)}).encode()
    request = urllib.request.Request(  # noqa: S310 - fixed https URL
        f"https://huggingface.co/api/models/{repo}/paths-info/{rev}",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        listed = {e["path"]: e for e in json.load(response)}
    failures = []
    for path, (size, digest) in PINNED_7B.items():
        got = listed.get(path) or {}
        sha = (got.get("lfs") or {}).get("oid")
        print(f"7B {path}: {got.get('size')} bytes, sha256 {sha}")
        if got.get("size") != size or sha != digest:
            failures.append(f"{path} differs from the pinned size and SHA-256")
    return failures


def main() -> int:
    if "--7b-hashes" in sys.argv:
        failures = check_7b_hashes()
        for line in failures:
            print("FAIL:", line)
        print("OK" if not failures else "FAILED")
        return 1 if failures else 0
    import torch  # noqa: PLC0415
    from safetensors import safe_open  # noqa: PLC0415

    scratch = Path(sys.argv[1])
    scratch.mkdir(parents=True, exist_ok=True)
    fetch(scratch)
    failures: list[str] = check_7b_hashes()

    official = torch.load(scratch / "official_3b.pth", map_location="cpu", weights_only=True, mmap=True)
    dit = safe_open(str(scratch / "comfy_3b_fp16.safetensors"), "pt")
    keys = set(dit.keys()) - {"positive_conditioning", "negative_conditioning"}
    if keys != set(official):
        failures.append(f"DiT key sets differ: {sorted(keys ^ set(official))[:5]}")
    bad = [k for k in official if k in keys and not torch.equal(official[k].half(), dit.get_tensor(k))]
    print(f"DiT: {len(official)} official tensors, {len(bad)} differ after the fp16 cast")
    failures += [f"DiT tensor {k} differs" for k in bad[:5]]

    for ours, theirs in (("positive_conditioning", "pos_emb.pt"), ("negative_conditioning", "neg_emb.pt")):
        emb = torch.load(scratch / theirs, map_location="cpu", weights_only=True)
        same = torch.equal(dit.get_tensor(ours), emb.to(torch.bfloat16))
        print(f"{ours} == {theirs} (bf16): {same}")
        if not same:
            failures.append(f"{ours} differs from {theirs}")

    vae_official = torch.load(scratch / "official_vae.pth", map_location="cpu", weights_only=True)
    vae = safe_open(str(scratch / "comfy_vae.safetensors"), "pt")
    bad = [k for k in vae_official if not torch.equal(vae_official[k].half(), vae.get_tensor(k))]
    print(f"VAE: {len(vae_official)} official tensors, {len(bad)} differ after the fp16 cast")
    if set(vae.keys()) != set(vae_official) or bad:
        failures.append("VAE differs from the official checkpoint")

    for name in ("comfy_3b_fp16.safetensors", "comfy_vae.safetensors", "numz_vae.safetensors"):
        print(f"sha256 {name}: {sha256(scratch / name)}")
    if sha256(scratch / "comfy_vae.safetensors") != sha256(scratch / "numz_vae.safetensors"):
        failures.append("the two independent VAE copies differ")

    for line in failures:
        print("FAIL:", line)
    print("OK" if not failures else "FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
