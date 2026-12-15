"""Record a Hub snapshot for a catalog ``import:`` entry, and print the entry's file list.

    HF_TOKEN=... python record_hub_snapshot.py <owner/name> <commit> [--profile diffusers-async]

Writes ``extensions/models/hub-snapshots/<owner>/<name>@<commit>.json`` in the
``medialake.hub-snapshot/v1`` shape gate G21 reads: the Hub API response at the commit (the
fields vetting uses) plus, for every selected non-LFS file, its SHA-256 and, for the small
JSON files the rules read, its content. Then it runs the vetting rules on the snapshot and
prints the ``files:`` block for the catalog entry, or the refusals.

A reviewer still decides trust and writes the rest of the entry; this only records facts.
HF_TOKEN is read from the environment, sent only to huggingface.co, and never written.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import hub_vetting as hv  # noqa: E402

ROOT = HERE.parents[1]
SNAPSHOTS = ROOT / "extensions" / "models" / "hub-snapshots"
API_FIELDS = (
    "cardData",
    "config",
    "gated",
    "id",
    "library_name",
    "pipeline_tag",
    "private",
    "securityRepoStatus",
    "sha",
    "siblings",
)
#: Files whose content the rules read; others are recorded by hash only.
CONTENT_SUFFIXES = (".json",)
CONTENT_MAX = 512 * 1024


def _get(url: str, token: str | None) -> bytes:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - fixed https host
        return resp.read()


def record(
    repo: str,
    revision: str,
    profile: str,
    token: str | None,
    scan_review: hv.ScanReview | None = None,
    license_override: hv.LicenseOverride | None = None,
    companion: str | None = None,
) -> tuple[Path, hv.Vetting]:
    if not hv.COMMIT_PATTERN.fullmatch(revision):
        raise SystemExit("the revision must be a full 40-character commit")
    api = json.loads(
        _get(
            f"{hv.HUB_SITE}/api/models/{repo}/revision/{revision}"
            "?blobs=true&securityStatus=true",
            token,
        )
    )
    if api.get("sha") != revision:
        raise SystemExit(f"the Hub answered commit {api.get('sha')}, not {revision}")
    api = {k: api[k] for k in API_FIELDS if k in api}
    prof = hv.COMPANION_PROFILES[companion] if companion else hv.PROFILES[profile]
    selected, _ = hv.select_files(list(api.get("siblings") or []), prof)
    files: dict[str, dict[str, str]] = {}
    for f in selected:
        if f.lfs:
            continue
        body = _get(f"{hv.HUB_SITE}/{repo}/resolve/{revision}/{f.path}", token)
        if hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest() != f.git_sha1:  # noqa: S324
            raise SystemExit(
                f"{f.path}: the downloaded bytes do not match the Hub blob id"
            )
        entry = {"git_sha1": f.git_sha1, "sha256": hashlib.sha256(body).hexdigest()}
        if f.path.endswith(CONTENT_SUFFIXES) and len(body) <= CONTENT_MAX:
            entry["content"] = body.decode("utf-8")
        files[f.path] = entry
    snapshot = {
        "api_version": "medialake.hub-snapshot/v1",
        "recorded_at": dt.date.today().isoformat(),
        "request": {"repo": repo, "revision": revision},
        "api": api,
        "files": dict(sorted(files.items())),
    }
    path = SNAPSHOTS / f"{repo}@{revision}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    contents = {k: v["content"].encode() for k, v in files.items() if "content" in v}
    vetting = hv.vet_hub_model(
        repo=repo,
        revision=revision,
        profile=prof,
        api=api,
        contents=contents,
        has_import_token=True,
        scan_review=scan_review,
        license_override=license_override,
    )
    vetting.selected = [
        f if f.lfs else dataclasses.replace(f, sha256=files[f.path]["sha256"])
        for f in vetting.selected
    ]
    return path, vetting


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("repo")
    ap.add_argument("revision")
    ap.add_argument("--profile", default="diffusers-async")
    ap.add_argument(
        "--scan-review",
        action="store_true",
        help="vet as the catalog entry will, with a scan_review (the entry carries the real one)",
    )
    ap.add_argument(
        "--license",
        help="vet as the entry will, with a license_override naming this scoped SPDX id",
    )
    ap.add_argument(
        "--companion",
        choices=sorted(hv.COMPANION_PROFILES),
        help="the repository is a companion of this kind (a ControlNet), not a model",
    )
    args = ap.parse_args()
    override = (
        hv.LicenseOverride("recording", args.license, "recording", "recorder", "none")
        if args.license
        else None
    )
    review = (
        hv.ScanReview(decision="recording", reviewer="recorder", mr="none")
        if args.scan_review
        else None
    )
    path, v = record(
        args.repo,
        args.revision,
        args.profile,
        os.environ.get("HF_TOKEN"),
        review,
        override,
        args.companion,
    )
    print(f"wrote {path.relative_to(ROOT)}")
    if v.refusals:
        for r in v.refusals:
            print(f"REFUSED {r.rule} {r.code}: {r.message}")
        raise SystemExit(1)
    print(f"license {v.license}, gated {v.gated}, fit {json.dumps(v.fit)}")
    print("    files:")
    for f in v.selected:
        parts = [f"file: {f.path}", f"size: {f.size}", f"lfs: {str(f.lfs).lower()}"]
        parts.append(f"sha256: {f.sha256}")
        if not f.lfs:
            parts.append(f"git_sha1: {f.git_sha1}")
        print("      - {" + ", ".join(parts) + "}")


if __name__ == "__main__":
    main()
