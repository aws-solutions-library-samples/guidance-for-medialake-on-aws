#!/usr/bin/env python3
"""Resolve every external base image to its current digest and write the lock.

``layers/build_config/base-images.lock.json`` pins each external ``FROM`` reference
under ``extensions/`` to a digest (see ``layers/build_config/base_image_lock.py``).
This tool is the only writer of that file:

    python3 scripts/bump-base-images.py            # resolve and rewrite the lock
    python3 scripts/bump-base-images.py --check    # report drift; write nothing

For each reference the tree uses (``base_image_lock.refs``):

- ``public.ecr.aws/<repo>:<tag>``: an anonymous pull token from
  ``https://public.ecr.aws/token/``, then ``HEAD /v2/<repo>/manifests/<tag>``; the
  digest is the ``Docker-Content-Digest`` header (the image index for a
  multi-platform tag, so each build pulls its own platform from it);
- ``<account>.dkr.ecr.<region>.amazonaws.com/<repo>:<tag>``: ``aws ecr
  batch-get-image`` with the caller's credentials (``AWS_PROFILE`` from the
  environment). AWS Deep Learning Container repositories allow that read to any
  account.

An unresolvable reference fails the run; nothing is written. A reference whose
digest did not move keeps its ``resolved_at`` date. Entries no Dockerfile uses are
dropped. Run it in a reviewed change: every image whose base moved rebuilds on the
next deploy, and pipelines keep their old image until redeployed.

Stdlib only (plus the AWS CLI for ECR references).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LOCK_MODULE = REPO_ROOT / "layers" / "build_config" / "base_image_lock.py"

_PUBLIC_ECR = "public.ecr.aws"
_PRIVATE_ECR = re.compile(r"^(\d{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_MANIFEST_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
)
_TIMEOUT = 30
_RETRIES = 5


class ResolveError(Exception):
    pass


def _lock_module():
    spec = importlib.util.spec_from_file_location("_bump_base_image_lock", LOCK_MODULE)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def split_ref(ref: str) -> tuple[str, str, str]:
    """``(registry, repository, tag)``; a reference without a registry or tag is refused."""
    registry, _, rest = ref.partition("/")
    if not rest or "." not in registry:
        raise ResolveError(
            f"{ref}: name the registry explicitly (public.ecr.aws/... or an ECR host)"
        )
    colon = rest.rfind(":")
    if colon <= rest.rfind("/"):
        raise ResolveError(f"{ref}: no tag")
    return registry, rest[:colon], rest[colon + 1 :]


def _open(req: urllib.request.Request | str):
    """``urlopen`` that waits out public ECR's anonymous rate limit (HTTP 429)."""
    for attempt in range(_RETRIES):
        try:
            return urllib.request.urlopen(req, timeout=_TIMEOUT)
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == _RETRIES - 1:
                raise
            retry_after = exc.headers.get("Retry-After", "")
            time.sleep(int(retry_after) if retry_after.isdigit() else 2 ** (attempt + 1))
    raise AssertionError("unreachable")


def _public_ecr_digest(repo: str, tag: str) -> str:
    scope = urllib.parse.quote(f"repository:{repo}:pull", safe=":/")
    with _open(f"https://{_PUBLIC_ECR}/token/?scope={scope}") as resp:
        token = json.load(resp)["token"]
    req = urllib.request.Request(
        f"https://{_PUBLIC_ECR}/v2/{repo}/manifests/{tag}",
        method="HEAD",
        headers={"Authorization": f"Bearer {token}", "Accept": ", ".join(_MANIFEST_TYPES)},
    )
    with _open(req) as resp:
        return resp.headers.get("Docker-Content-Digest", "")


def _private_ecr_digest(account: str, region: str, repo: str, tag: str) -> str:
    cmd = [
        "aws",
        "ecr",
        "batch-get-image",
        "--registry-id",
        account,
        "--region",
        region,
        "--repository-name",
        repo,
        "--image-ids",
        f"imageTag={tag}",
        # Every manifest type, so ECR returns the stored manifest (and its digest)
        # instead of converting it.
        "--accepted-media-types",
        *_MANIFEST_TYPES,
        "--query",
        "images[0].imageId.imageDigest",
        "--output",
        "text",
        "--no-cli-pager",
    ]
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
    if done.returncode != 0:
        raise ResolveError(done.stderr.strip() or f"aws exited {done.returncode}")
    return done.stdout.strip()


def resolve(ref: str) -> str:
    registry, repo, tag = split_ref(ref)
    try:
        if registry == _PUBLIC_ECR:
            digest = _public_ecr_digest(repo, tag)
        elif match := _PRIVATE_ECR.match(registry):
            digest = _private_ecr_digest(match.group(1), match.group(2), repo, tag)
        else:
            raise ResolveError(f"{ref}: unsupported registry {registry}")
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        raise ResolveError(f"{ref}: {exc}") from exc
    if not _DIGEST.match(digest or ""):
        raise ResolveError(f"{ref}: registry returned no sha256 digest ({digest!r})")
    return digest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="report drift and exit 1; write nothing")
    args = ap.parse_args(argv)

    lockmod = _lock_module()
    lock_path: Path = lockmod.LOCK_PATH
    try:
        current = json.loads(lock_path.read_text(encoding="utf-8")).get("images", {})
    except FileNotFoundError:
        current = {}

    today = datetime.now(UTC).date().isoformat()
    images: dict[str, dict[str, str]] = {}
    failed: list[str] = []
    for ref in lockmod.refs(REPO_ROOT):
        try:
            digest = resolve(ref)
        except ResolveError as exc:
            print(f"error: {exc}", file=sys.stderr)
            failed.append(ref)
            continue
        old = current.get(ref) or {}
        resolved_at = old.get("resolved_at") if old.get("digest") == digest else today
        images[ref] = {"digest": digest, "resolved_at": resolved_at or today}
        print(f"{ref} {digest}")
    if failed:
        print(
            f"\n{len(failed)} reference(s) could not be resolved; lock not written", file=sys.stderr
        )
        return 1

    drift = []
    for ref in sorted(set(images) | set(current)):
        old = (current.get(ref) or {}).get("digest")
        new = (images.get(ref) or {}).get("digest")
        if old != new:
            drift.append(f"{ref}: {old or '(absent)'} -> {new or '(unused, dropped)'}")

    if args.check:
        if drift:
            print("\nlock drift:\n  " + "\n  ".join(drift))
            return 1
        print("\nlock is current")
        return 0

    text = json.dumps({"images": images}, indent=2, sort_keys=True) + "\n"
    lock_path.write_text(text, encoding="utf-8")
    print(
        f"\nwrote {lock_path.relative_to(REPO_ROOT)} ({len(images)} images, {len(drift)} changed)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
