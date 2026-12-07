#!/usr/bin/env python3
"""The staging project's ``VET_ONLY`` and ``TOKEN_CHECK`` modes.

Both run inside the ``modelctl-preflight`` workflow's CodeBuild build, under a per-run role,
and are the only code that calls the Hub or reads the Hub import token (R8.5a). Each
writes one redacted result to ``models-staging/<runId>/result.json`` for the trusted finalizer
and never writes the token, a token prefix or a request header anywhere.

``VET_ONLY``
    Fetch ``/api/models/<repo>/revision/<sha>?blobs=true&securityStatus=true``, select the
    profile's files, download every selected non-LFS file (configs, indexes, tokenizers: small)
    and check each against its Git blob SHA-1, then run :func:`hub_vetting.vet_hub_model`.
    The result lists every selected file with its SHA-256: LFS files from ``lfs.sha256``,
    the rest from the bytes just read. Weights are not downloaded here; staging
    verifies them while it streams them.

``TOKEN_CHECK``
    Call ``/api/whoami-v2`` with the token and decide ``valid`` or ``invalid``
    (:func:`check_import_token`): a fine-grained token that can read gated public repositories
    and holds no write, admin or inference permission.

Usage (the buildspec passes these from the workflow's environment)::

    python3 hub_preflight.py vet-only --run-id R --bucket B --repo O/N --revision SHA \\
        --profile diffusers-async [--license-override JSON]
    python3 hub_preflight.py token-check --run-id R --bucket B
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import urllib.error
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hub_vetting as hv  # noqa: E402


def _stage_bundle() -> Any:
    name = "stage_bundle"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / "stage_bundle.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


HUB = "https://huggingface.co"
#: Every selected non-LFS file is read in full; these bounds keep a hostile repository from
#: filling the build's disk or memory with a "config".
MAX_SMALL_FILE = 16 * 1024 * 1024
MAX_SMALL_TOTAL = 64 * 1024 * 1024
#: Permissions that disqualify an import token. Matched on the permission name.
_FORBIDDEN_PERMISSION = (".write", "admin", "inference.")

Open = Callable[[str], IO[bytes]]


class PreflightFailure(Exception):
    """A typed failure of the run itself (not a vetting refusal), recorded for the finalizer."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def default_open(token: str | None, *, timeout: float = 60) -> Open:
    sb = _stage_bundle()

    def open_url(url: str) -> IO[bytes]:
        try:
            return sb.open_https(url, token=token, timeout=timeout)
        except sb.StagingError as exc:
            raise PreflightFailure(exc.code, exc.message) from exc

    return open_url


def _read_json(open_url: Open, url: str) -> Any:
    with open_url(url) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


# ── TOKEN_CHECK ───────────────────────────────────────────────────────────


def check_import_token(
    whoami: Mapping[str, Any],
) -> tuple[bool, str | None, dict[str, Any]]:
    """``(valid, reason, facts)`` for a ``whoami-v2`` response.

    ``facts`` are non-secret and shown to the operator: the account the token belongs to
    (whose terms acceptances count), whether it is fine-grained, whether it can read gated
    repositories, and the names of any permissions that disqualify it.
    """
    auth = whoami.get("auth") or {}
    token = auth.get("accessToken") or {}
    fine = token.get("fineGrained") or {}
    permissions = list(fine.get("global") or [])
    for scoped in fine.get("scoped") or []:
        permissions.extend(scoped.get("permissions") or [])
    forbidden = sorted(
        {p for p in permissions if any(f in p for f in _FORBIDDEN_PERMISSION)}
    )
    facts = {
        "account": whoami.get("name"),
        "fineGrained": token.get("role") == "fineGrained",
        "canReadGatedRepos": fine.get("canReadGatedRepos") is True,
        "forbiddenPermissions": forbidden,
    }
    if not facts["fineGrained"]:
        role = token.get("role") or "unknown"
        return False, f"the token is a {role} token; create a fine-grained token", facts
    if not facts["canReadGatedRepos"]:
        return (
            False,
            "the token cannot read gated repositories: tick 'Read access to contents of all "
            f"public gated repos you can access' at {hv.TOKENS_URL}",
            facts,
        )
    if forbidden:
        return (
            False,
            f"the token holds permissions an import token must not have: {', '.join(forbidden)}; "
            f"remove them at {hv.TOKENS_URL}",
            facts,
        )
    return True, None, facts


def token_check(token: str | None, open_url: Open | None = None) -> dict[str, Any]:
    if not token:
        return {
            "status": "succeeded",
            "mode": "token-check",
            "valid": False,
            "reason": "no Hub import token is set",
            "facts": {},
        }
    open_url = open_url or default_open(token)
    try:
        whoami = _read_json(open_url, f"{HUB}/api/whoami-v2")
    except PreflightFailure as exc:
        if (
            exc.code == "GATED_ACCESS_DENIED"
        ):  # 401/403 on whoami: the token itself is refused
            return {
                "status": "succeeded",
                "mode": "token-check",
                "valid": False,
                "reason": "the Hub refused the token (revoked or mistyped)",
                "facts": {},
            }
        raise
    valid, reason, facts = check_import_token(whoami)
    return {
        "status": "succeeded",
        "mode": "token-check",
        "valid": valid,
        "reason": reason,
        "facts": facts,
    }


# ── VET_ONLY ──────────────────────────────────────────────────────────────


def _file_url(repo: str, revision: str, path: str) -> str:
    from urllib.parse import quote

    owner, name = repo.split("/")
    return f"{HUB}/{quote(owner, safe='')}/{quote(name, safe='')}/resolve/{revision}/{quote(path)}"


def vet_only(
    *,
    repo: str,
    revision: str,
    profile: str,
    token: str | None,
    license_override: hv.LicenseOverride | None = None,
    scan_review: hv.ScanReview | None = None,
    open_url: Open | None = None,
) -> dict[str, Any]:
    """Vet one repository at one commit and return the redacted result."""
    hv.check_repo_id(repo, revision)  # before any request, so nothing raw reaches a URL
    open_url = open_url or default_open(token)
    try:
        api = _read_json(open_url, HUB + hv.api_path(repo, revision))
    except urllib.error.HTTPError as exc:
        refusal = hv.Refusal(
            "REPO_ID_INVALID",
            "R9.1",
            f"the Hub answered {exc.code} for {repo}@{revision}",
        )
        return _result(
            repo, revision, profile, refusals=[refusal], token_used=bool(token)
        )
    first = hv.vet_hub_model(
        repo=repo,
        revision=revision,
        profile=profile,
        api=api,
        has_import_token=bool(token),
        license_override=license_override,
        scan_review=scan_review,
    )
    if any(r.code == "REPO_ID_INVALID" for r in first.refusals):
        return {
            **first.as_dict(),
            "status": "succeeded",
            "mode": "vet-only",
            "tokenUsed": bool(token),
        }
    contents: dict[str, bytes] = {}
    hashes: dict[str, str] = {}
    gated_without_token = first.gated and not token
    if not gated_without_token:
        total = 0
        for f in first.selected:
            if f.lfs:
                continue
            if f.size > MAX_SMALL_FILE or total + f.size > MAX_SMALL_TOTAL:
                first.refusals.append(
                    hv.Refusal(
                        "FILE_NOT_ALLOWED",
                        "R9.2",
                        f"{f.path} ({f.size} bytes) is too large for a non-LFS file",
                    )
                )
                continue
            total += f.size
            verifier = hv.StreamingVerifier(f)
            chunks = []
            with open_url(_file_url(repo, revision, f.path)) as resp:
                while chunk := resp.read(1024 * 1024):
                    verifier.update(chunk)
                    chunks.append(chunk)
            try:
                hashes[f.path] = verifier.finish()
            except hv.Refusal as r:
                first.refusals.append(r)
                continue
            if f.path.endswith(".json"):
                contents[f.path] = b"".join(chunks)
    final = hv.vet_hub_model(
        repo=repo,
        revision=revision,
        profile=profile,
        api=api,
        contents=contents,
        has_import_token=bool(token),
        license_override=license_override,
        scan_review=scan_review,
    )
    # Size and hash refusals found while reading are not visible to the second pass.
    seen = {(r.code, r.message) for r in final.refusals}
    final.refusals.extend(r for r in first.refusals if (r.code, r.message) not in seen)
    out = final.as_dict()
    for entry in out["files"]:
        if not entry["lfs"] and entry["file"] in hashes:
            entry["sha256"] = hashes[entry["file"]]
    if final.passed and any("sha256" not in e for e in out["files"]):
        missing = [e["file"] for e in out["files"] if "sha256" not in e]
        out["refusals"].append(
            hv.Refusal(
                "HASH_MISMATCH", "R9.8", f"no SHA-256 for {missing[:3]}"
            ).as_dict()
        )
        out["passed"] = False
    return {**out, "status": "succeeded", "mode": "vet-only", "tokenUsed": bool(token)}


def _result(
    repo: str,
    revision: str,
    profile: str,
    *,
    refusals: list[hv.Refusal],
    token_used: bool,
) -> dict[str, Any]:
    return {
        "status": "succeeded",
        "mode": "vet-only",
        "repo": repo,
        "revision": revision,
        "profile": profile,
        "rulesVersion": hv.RULES_VERSION,
        "passed": False,
        "files": [],
        "refusals": [r.as_dict() for r in refusals],
        "tokenUsed": token_used,
    }


# ── entry point ───────────────────────────────────────────────────────────


def result_key(run_id: str) -> str:
    return _stage_bundle().result_key(run_id)


def write_result(s3: Any, bucket: str, run_id: str, result: Mapping[str, Any]) -> None:
    body = json.dumps({**result, "runId": run_id}, sort_keys=True, indent=2).encode(
        "utf-8"
    )
    if b"hf_" in body:
        # Defense in depth: nothing in a result is ever a token, so a token-shaped value means
        # something leaked into a message. Refuse to write it rather than store it.
        import re  # noqa: PLC0415

        if re.search(rb"hf_[A-Za-z0-9]{20,}", body):
            raise PreflightFailure(
                "TOKEN_IN_RESULT", "a token-shaped value reached the result"
            )
    s3.put_object(
        Bucket=bucket, Key=result_key(run_id), Body=body, ContentType="application/json"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Hub preflight modes of the staging project"
    )
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("vet-only", "token-check"):
        p = sub.add_parser(name)
        p.add_argument("--run-id", required=True)
        p.add_argument("--bucket", required=True)
        p.add_argument("--region", default=os.environ.get("AWS_REGION"))
        p.add_argument("--token-env", default="HF_TOKEN")
        if name == "vet-only":
            p.add_argument("--repo", required=True)
            p.add_argument("--revision", required=True)
            p.add_argument("--profile", required=True)
            p.add_argument("--license-override", default="")
    args = ap.parse_args(argv)

    import boto3  # noqa: PLC0415 — the build image installs it; tests never reach here

    s3 = boto3.client("s3", region_name=args.region)
    token = os.environ.get(args.token_env) or None
    try:
        if args.mode == "token-check":
            result = token_check(token)
        else:
            # The catalog entry's reviewed decisions, in one JSON argument: a license
            # override and, under ``scan_review``, an accepted incomplete Hub scan.
            override = None
            scan_review = None
            if args.license_override:
                o = json.loads(args.license_override)
                if "license_name" in o:
                    override = hv.LicenseOverride(
                        o["license_name"],
                        o["spdx"],
                        o["decision"],
                        o["reviewer"],
                        o["mr"],
                    )
                if isinstance(o.get("scan_review"), dict):
                    s = o["scan_review"]
                    scan_review = hv.ScanReview(s["decision"], s["reviewer"], s["mr"])
            result = vet_only(
                repo=args.repo,
                revision=args.revision,
                profile=args.profile,
                token=token,
                license_override=override,
                scan_review=scan_review,
            )
    except (PreflightFailure, hv.Refusal) as exc:
        code = getattr(exc, "code", "BUILD_FAILED")
        message = getattr(exc, "message", str(exc))
        print(f"ERROR {code}: {message}")  # noqa: T201
        write_result(
            s3,
            args.bucket,
            args.run_id,
            {
                "status": "failed",
                "mode": args.mode,
                "errorCode": code,
                "message": message[:1000],
            },
        )
        return 1
    write_result(s3, args.bucket, args.run_id, result)
    verdict = result.get("passed", result.get("valid"))
    print(f"{args.mode}: {'pass' if verdict else 'refused'}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
