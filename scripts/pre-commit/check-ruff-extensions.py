#!/usr/bin/env python3
"""Gate `ruff check` on `extensions/` against a checked-in baseline: only NEW findings fail.

`extensions/` (pipeline nodes, connectors, images, agents) carried hundreds of ruff
findings across code owned by several people, so a plain `ruff check extensions/` gate
would have failed on day one. The safe auto-fixes were applied in one commit; what is
left is recorded in ``ruff-extensions-baseline.json`` beside this script, as a count per
(file, rule). A file whose count for a rule rises above its baseline fails; anything at
or below passes. Counts rather than line numbers, so an edit that moves an old finding
does not read as a new one.

The baseline is a CEILING. It may shrink, never grow: fix a finding, then run
``--update`` to lower it. Adding to it to get a red check through defeats the gate.

Ruff must be the pinned version (``ruff==`` in backend/pyproject.toml), because another
version reports a different set of findings and every difference would read as new.

Usage:
    scripts/pre-commit/check-ruff-extensions.py              # whole tree (CI)
    scripts/pre-commit/check-ruff-extensions.py FILE...      # only these files (pre-commit)
    scripts/pre-commit/check-ruff-extensions.py --update     # rewrite the baseline
Environment:
    RUFF   ruff executable (default: backend/.venv, then infra/.venv, then PATH)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("ruff-extensions-baseline.json")
SCOPE = "extensions"
_PIN_RE = re.compile(r"""ruff\s*==\s*([0-9]+\.[0-9]+\.[0-9]+)""")


def pinned_version() -> str:
    match = _PIN_RE.search((ROOT / "backend" / "pyproject.toml").read_text())
    if not match:
        raise SystemExit("check-ruff-extensions: no ruff== pin in backend/pyproject.toml")
    return match.group(1)


def find_ruff() -> str:
    if os.environ.get("RUFF"):
        return os.environ["RUFF"]
    for venv in ("backend", "infra"):
        candidate = ROOT / venv / ".venv" / "bin" / "ruff"
        if candidate.exists():
            return str(candidate)
    found = shutil.which("ruff")
    if not found:
        raise SystemExit("check-ruff-extensions: ruff not found (set RUFF, or `make test-setup`)")
    return found


def ruff_version(ruff: str) -> str:
    out = subprocess.run([ruff, "--version"], capture_output=True, text=True, check=True)
    return out.stdout.split()[-1]


def findings(ruff: str, paths: list[str]) -> Counter[tuple[str, str]]:
    """Count of findings per (repo-relative file, rule code)."""
    proc = subprocess.run(
        # --force-exclude: honour ruff.toml's excludes for files passed by name too.
        [
            ruff,
            "check",
            "--no-fix",
            "--exit-zero",
            "--force-exclude",
            "--output-format",
            "json",
            *paths,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"check-ruff-extensions: ruff exited {proc.returncode}")
    counts: Counter[tuple[str, str]] = Counter()
    for item in json.loads(proc.stdout or "[]"):
        rel = Path(item["filename"]).resolve().relative_to(ROOT).as_posix()
        counts[(rel, item.get("code") or "syntax-error")] += 1
    return counts


def load_baseline() -> Counter[tuple[str, str]]:
    if not BASELINE.exists():
        return Counter()
    data = json.loads(BASELINE.read_text())
    return Counter(
        {(path, code): n for path, rules in data["findings"].items() for code, n in rules.items()}
    )


def write_baseline(counts: Counter[tuple[str, str]], version: str) -> None:
    by_file: dict[str, dict[str, int]] = {}
    for (path, code), n in sorted(counts.items()):
        by_file.setdefault(path, {})[code] = n
    payload = {
        "_comment": (
            "Ruff findings in extensions/ that predate the gate. A ceiling: it may shrink, "
            "never grow. Regenerate with scripts/pre-commit/check-ruff-extensions.py --update."
        ),
        "ruff": version,
        "total": sum(counts.values()),
        "findings": by_file,
    }
    BASELINE.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n")


def compare(
    current: Counter[tuple[str, str]],
    baseline: Counter[tuple[str, str]],
    files: set[str] | None,
) -> tuple[list[str], list[str]]:
    """(new findings, baseline entries that can shrink), limited to ``files`` when given."""
    keys = set(current) | set(baseline)
    if files is not None:
        keys = {k for k in keys if k[0] in files}
    new, shrinkable = [], []
    for path, code in sorted(keys):
        have, allowed = current.get((path, code), 0), baseline.get((path, code), 0)
        if have > allowed:
            new.append(f"{path}: {code} x{have} (baseline {allowed})")
        elif have < allowed:
            shrinkable.append(f"{path}: {code} x{have} (baseline {allowed})")
    return new, shrinkable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", help="limit the check to these files")
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    args = parser.parse_args()

    ruff = find_ruff()
    version, pinned = ruff_version(ruff), pinned_version()
    if version != pinned:
        print(
            f"check-ruff-extensions: ruff {version} at {ruff}, but the repo pins {pinned}. "
            "Another version reports different findings; use the pinned one.",
            file=sys.stderr,
        )
        return 2

    if args.update:
        if args.files:
            parser.error("--update rewrites the whole baseline; pass no files")
        counts = findings(ruff, [SCOPE])
        write_baseline(counts, version)
        print(f"Wrote {sum(counts.values())} finding(s) to {BASELINE.relative_to(ROOT)}.")
        return 0

    files = [f for f in args.files if f.endswith(".py")] if args.files else None
    if files == []:
        return 0
    current = findings(ruff, files or [SCOPE])
    rel_files = {Path(f).resolve().relative_to(ROOT).as_posix() for f in files} if files else None
    new, shrinkable = compare(current, load_baseline(), rel_files)

    if shrinkable:
        print(
            f"Note: {len(shrinkable)} baseline entr{'y' if len(shrinkable) == 1 else 'ies'} "
            "can shrink (findings were fixed). Run with --update to lower the ceiling."
        )
    if new:
        print(f"FAIL: {len(new)} NEW ruff finding(s) in extensions/ above the baseline:")
        for line in new:
            print(f"  {line}")
        print(
            "Fix them (`ruff check <file>` shows each one). The baseline is a ceiling; "
            "do not raise it to pass."
        )
        return 1
    print("OK: no ruff findings in extensions/ above the baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
