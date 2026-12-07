#!/usr/bin/env python3
"""Validate the openwiki/ bundle against OKF v0.2 plus this bundle's extensions.

OKF v0.2 conformance (SPEC.md):
  1. Every non-reserved .md file has a parseable YAML frontmatter block.
  2. Every frontmatter block has a non-empty `type`.
  3. Reserved files: index.md has no frontmatter (except okf_version at the
     bundle root); log.md date headings are ISO 8601 YYYY-MM-DD.

Bundle extensions (stricter than the spec; OKF consumers may ignore them):
  - `id` extension keys are unique across the bundle.
  - `relationships[].target` resolves to a known id or an existing repo path.
  - `generated.at` / `verified[].at` are ISO 8601 datetimes with a UTC offset.
  - `status` is one of draft|stable|deprecated when present.
"""

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2] / "openwiki"
REPO = ROOT.parent
RESERVED = ("index.md", "log.md")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def parse(path):
    text = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None, text
    try:
        return yaml.safe_load(m.group(1)), m.group(2)
    except yaml.YAMLError as e:
        raise ValueError(f"unparseable frontmatter: {e}")


def check_ts(errors, rel, label, value):
    # YAML parses an unquoted ISO timestamp (the form OpenWiki writes) into a datetime; that is
    # the same instant, so accept it when it carries an offset.
    import datetime as _dt
    if isinstance(value, _dt.datetime) and value.tzinfo is not None:
        return
    if not isinstance(value, str) or not ISO_RE.match(value):
        errors.append(f"{rel}: {label} is not an ISO 8601 datetime with offset: {value!r}")


def main():
    errors = []
    ids = {}
    concepts = []

    for p in sorted(ROOT.rglob("*.md")):
        rel = p.relative_to(ROOT).as_posix()
        if p.name == "index.md":
            fm, _ = parse(p)
            if rel == "index.md":
                if not fm or fm.get("okf_version") != "0.2":
                    errors.append("index.md: bundle root must declare okf_version: \"0.2\"")
                if fm and set(fm) - {"okf_version"}:
                    errors.append("index.md: root index frontmatter may only carry okf_version")
            elif fm is not None:
                errors.append(f"{rel}: non-root index.md must not have frontmatter")
            continue
        if p.name == "INSTRUCTIONS.md" and p.parent == ROOT:
            continue  # OpenWiki's own brief: reserved by the tool, not a concept
        if p.name == "log.md":
            for h in re.findall(r"^## (.+)$", p.read_text(), re.M):
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", h.strip()):
                    errors.append(f"{rel}: log heading not ISO 8601 date: {h!r}")
            continue
        try:
            fm, body = parse(p)
        except ValueError as e:
            errors.append(f"{rel}: {e}")
            continue
        if fm is None:
            errors.append(f"{rel}: concept has no frontmatter")
            continue
        if not (isinstance(fm.get("type"), str) and fm["type"].strip()):
            errors.append(f"{rel}: missing or empty required `type`")
        concepts.append((rel, fm))

        if fm.get("id"):
            if fm["id"] in ids:
                errors.append(f"{rel}: duplicate id {fm['id']} (also {ids[fm['id']]})")
            ids[fm["id"]] = rel
        if fm.get("status") not in (None, "draft", "stable", "deprecated"):
            errors.append(f"{rel}: invalid status {fm['status']!r}")
        gen = fm.get("generated")
        if gen is not None:
            if not isinstance(gen, dict) or not gen.get("by"):
                errors.append(f"{rel}: generated must be a mapping with `by`")
            elif gen.get("at"):
                check_ts(errors, rel, "generated.at", gen["at"])
        ver = fm.get("verified")
        if ver is not None:
            entries = ver if isinstance(ver, list) else [ver]  # bare mapping = 1-elem list
            for v in entries:
                if not isinstance(v, dict) or not v.get("by") or not v.get("at"):
                    errors.append(f"{rel}: verified entries need `by` and `at`")
                else:
                    check_ts(errors, rel, "verified[].at", v["at"])
        for s in fm.get("sources") or []:
            if not isinstance(s, dict) or not s.get("resource"):
                errors.append(f"{rel}: sources entries require `resource`")

    for rel, fm in concepts:
        for r in fm.get("relationships") or []:
            tgt = r.get("target", "")
            if tgt in ids:
                continue
            if (REPO / tgt).exists() or (ROOT / tgt).exists():
                continue
            errors.append(f"{rel}: relationship target unresolved: {tgt!r}")

    if errors:
        print("\n".join(errors))
        print(f"OKF validation FAILED: {len(errors)} error(s).")
        return 1
    print(f"OKF v0.2 validation passed: {len(concepts)} concept(s), "
          f"{len(ids)} extension id(s), root index + log OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
