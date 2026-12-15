"""Vendor the SeedVR2 inference code into ``extensions/images/seedvr-serving``.

    python3 scripts/model_runtime/vendor_seedvr2.py <path to a checkout of the upstream repo>
    python3 scripts/model_runtime/vendor_seedvr2.py --check

An OFFLINE, reviewed step. It never runs at build or deploy time and the image never downloads
code: the files are committed. The upstream is ``numz/ComfyUI-SeedVR2_VideoUpscaler`` (Apache-2.0,
derived from ByteDance-Seed/SeedVR, Apache-2.0) at the commit pinned below.

What it does:

* copies the listed files, byte for byte, from the checkout's ``src/`` to
  ``<image>/src/seedvr2/`` (the relative imports in them keep working);
* writes ``<image>/UPSTREAM.json``: the pinned commit, the licence, and the SHA-256 of every
  vendored file and of its upstream original (``replaced`` files are Media Lake's own, see
  below);
* with ``--check`` it recomputes the hashes of the committed tree and fails on any drift. A test
  runs the same check, so a hand edit of a vendored file cannot slip in.

The file list is the import closure of the inference path: the 3B and 7B DiTs, the video VAE, the
diffusion schedule/sampler, the resize transforms, the colour fix and ``VideoDiffusionInfer``.
It holds no file that reads a file, opens a socket, unpickles or imports by name (a test scans
for that). The two Comfy-oriented modules the closure would pull in
(``optimization/memory_manager.py``, ``optimization/compatibility.py``) are replaced by small
hand-written ones that keep only the symbols the closure uses; upstream's are 87 KB of device,
GGUF, flash/sage-attention and Apple-MPS handling this image does not run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGE = ROOT / "extensions" / "images" / "seedvr-serving" / "1.0.0"
VENDORED = IMAGE / "src" / "seedvr2"
MANIFEST = IMAGE / "UPSTREAM.json"

UPSTREAM_REPO = "https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler"
UPSTREAM_COMMIT = "f7362118d67db1045f4374428a0f5c814c7d0b7a"
LICENSE = "Apache-2.0"

#: Paths under the upstream ``src/``, copied verbatim.
VERBATIM = (
    "__init__.py",
    "common/__init__.py",
    "common/cache.py",
    "common/diffusion/__init__.py",
    "common/diffusion/config.py",
    "common/diffusion/samplers/base.py",
    "common/diffusion/samplers/euler.py",
    "common/diffusion/schedules/base.py",
    "common/diffusion/schedules/lerp.py",
    "common/diffusion/timesteps/base.py",
    "common/diffusion/timesteps/sampling/trailing.py",
    "common/diffusion/types.py",
    "common/diffusion/utils.py",
    "common/distributed/__init__.py",
    "common/distributed/advanced.py",
    "common/distributed/basic.py",
    "common/distributed/ops.py",
    "common/half_precision_fixes.py",
    "common/logger.py",
    "common/seed.py",
    "core/__init__.py",
    "core/infer.py",
    "data/image/transforms/area_resize.py",
    "data/image/transforms/divisible_crop.py",
    "data/image/transforms/na_resize.py",
    "data/image/transforms/side_resize.py",
    "models/dit_3b/attention.py",
    "models/dit_3b/embedding.py",
    "models/dit_3b/mlp.py",
    "models/dit_3b/mm.py",
    "models/dit_3b/modulation.py",
    "models/dit_3b/na.py",
    "models/dit_3b/nablocks/__init__.py",
    "models/dit_3b/nablocks/attention/__init__.py",
    "models/dit_3b/nablocks/attention/mmattn.py",
    "models/dit_3b/nablocks/mmsr_block.py",
    "models/dit_3b/nadit.py",
    "models/dit_3b/normalization.py",
    "models/dit_3b/patch/__init__.py",
    "models/dit_3b/patch/patch_v1.py",
    "models/dit_3b/rope.py",
    "models/dit_3b/window.py",
    "models/dit_7b/attention.py",
    "models/dit_7b/blocks/__init__.py",
    "models/dit_7b/blocks/mmdit_window_block.py",
    "models/dit_7b/embedding.py",
    "models/dit_7b/mlp.py",
    "models/dit_7b/mm.py",
    "models/dit_7b/modulation.py",
    "models/dit_7b/na.py",
    "models/dit_7b/nablocks/__init__.py",
    "models/dit_7b/nablocks/mmsr_block.py",
    "models/dit_7b/nadit.py",
    "models/dit_7b/normalization.py",
    "models/dit_7b/patch.py",
    "models/dit_7b/rope.py",
    "models/dit_7b/window.py",
    "models/video_vae_v3/modules/attn_video_vae.py",
    "models/video_vae_v3/modules/causal_inflation_lib.py",
    "models/video_vae_v3/modules/context_parallel_lib.py",
    "models/video_vae_v3/modules/global_config.py",
    "models/video_vae_v3/modules/types.py",
    "optimization/__init__.py",
    "optimization/performance.py",
    "utils/__init__.py",
    "utils/color_fix.py",
)

#: Upstream data files (paths from the repository root), copied verbatim under ``seedvr2/_upstream/``
#: for the test that checks ``seedvr_config.py`` against them. Never loaded by the image.
DATA = (
    "src/models/video_vae_v3/s8_c16_t4_inflation_sd3.yaml",
    "configs_3b/main.yaml",
    "configs_7b/main.yaml",
)

#: Media Lake's own replacements, committed in the image and not copied from upstream.
REPLACED = (
    "optimization/memory_manager.py",
    "optimization/compatibility.py",
)

#: Upstream files outside ``src/`` that travel with the code.
LICENSE_FILES = ("LICENSE",)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest(upstream: Path | None) -> dict:
    files = []
    for rel in VERBATIM:
        entry = {"path": rel, "sha256": sha256(VENDORED / rel), "verbatim": True}
        if upstream is not None:
            entry["upstreamSha256"] = sha256(upstream / "src" / rel)
        files.append(entry)
    for rel in DATA:
        entry = {"path": f"_upstream/{rel}", "sha256": sha256(VENDORED / "_upstream" / rel), "verbatim": True}
        if upstream is not None:
            entry["upstreamSha256"] = sha256(upstream / rel)
        files.append(entry)
    for rel in REPLACED:
        files.append({"path": rel, "sha256": sha256(VENDORED / rel), "verbatim": False})
    return {
        "schema": "medialake.vendored-source/v1",
        "name": "SeedVR2 inference code",
        "repository": UPSTREAM_REPO,
        "commit": UPSTREAM_COMMIT,
        "license": LICENSE,
        "licenseFile": "LICENSE-seedvr2",
        "derivedFrom": "https://github.com/ByteDance-Seed/SeedVR (Apache-2.0)",
        "files": files,
    }


def vendor(upstream: Path) -> None:
    head = (upstream / ".git" / "HEAD").exists()
    if head:
        import subprocess  # noqa: PLC0415 - an offline tool, never part of the image

        rev = subprocess.run(
            ["git", "-C", str(upstream), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if rev != UPSTREAM_COMMIT:
            sys.exit(f"the checkout is at {rev}, not {UPSTREAM_COMMIT}")
    for rel in VERBATIM:
        dest = VENDORED / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(upstream / "src" / rel, dest)
    for rel in DATA:
        dest = VENDORED / "_upstream" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(upstream / rel, dest)
    shutil.copyfile(upstream / "LICENSE", IMAGE / "LICENSE-seedvr2")
    MANIFEST.write_text(json.dumps(build_manifest(upstream), indent=2) + "\n")
    print(f"vendored {len(VERBATIM)} files at {UPSTREAM_COMMIT}; wrote {MANIFEST}")


def check() -> list[str]:
    """Differences between the committed tree and ``UPSTREAM.json`` (empty when they agree)."""
    problems: list[str] = []
    recorded = json.loads(MANIFEST.read_text())
    if recorded.get("commit") != UPSTREAM_COMMIT:
        problems.append(f"UPSTREAM.json commit is {recorded.get('commit')}, not {UPSTREAM_COMMIT}")
    listed = {f["path"]: f for f in recorded["files"]}
    expected = set(VERBATIM) | set(REPLACED) | {f"_upstream/{d}" for d in DATA}
    if set(listed) != expected:
        problems.append(f"file list differs: {sorted(set(listed) ^ expected)}")
    on_disk = {
        p.relative_to(VENDORED).as_posix()
        for p in VENDORED.rglob("*")
        if p.is_file() and p.suffix in (".py", ".yaml")
    }
    if on_disk != expected:
        problems.append(f"files on disk differ from the list: {sorted(on_disk ^ expected)}")
    for rel, entry in listed.items():
        path = VENDORED / rel
        if not path.is_file():
            problems.append(f"{rel} is missing")
        elif sha256(path) != entry["sha256"]:
            problems.append(f"{rel} was edited after vendoring")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("upstream", nargs="?", type=Path, help="a checkout of the upstream repo")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check or args.upstream is None:
        problems = check()
        for p in problems:
            print("DRIFT:", p)
        sys.exit(1 if problems else 0)
    vendor(args.upstream.resolve())


if __name__ == "__main__":
    main()
