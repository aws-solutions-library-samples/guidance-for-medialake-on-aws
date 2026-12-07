#!/usr/bin/env python3
"""Regenerate OKF v0.2 directory and root indexes from concept frontmatter."""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from public_export import is_published  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / "openwiki"
SECTIONS = {
    "concepts": "Platform Concepts",
    "domains": "Domain Services",
    "contracts": "Event Contracts",
    "integrations": "Integrations",
    "runbooks": "Runbooks",
    "reviews": "Review Reports",
    "indexes": "Registers & Records",
    "records": "Historical Records (designs, specs, plans, decisions; not code-verified)",
}


def frontmatter(path):
    match = re.match(r"^---\n(.*?)\n---\n", path.read_text(), re.S)
    return yaml.safe_load(match.group(1)) if match else {}


def concepts(base):
    return sorted(
        path for path in base.rglob("*.md") if path.name not in ("index.md", "log.md", "INSTRUCTIONS.md")
    )


def published(path):
    """Indexes list only pages the public tree has, so they are the same in both trees."""
    return is_published(path.relative_to(REPO).as_posix())


def main():
    counts = {}
    for directory, heading in SECTIONS.items():
        base = ROOT / directory
        if not base.is_dir():
            continue
        files = concepts(base)
        if published(base):
            files = [f for f in files if published(f)]
        counts[directory] = len(files)
        lines = [f"# {heading}", ""]
        for path in files:
            fm = frontmatter(path)
            title = fm.get("title") or path.stem
            description = " ".join(str(fm.get("description") or "No summary provided.").split())
            lines.append(
                f"* [{title}]({path.relative_to(base).as_posix()}) - {description}"
            )
        (base / "index.md").write_text("\n".join(lines) + "\n")

    lines = [
        "---",
        'okf_version: "0.2"',
        "---",
        "",
        "# Media Lake Knowledge Bundle",
        "",
        "Code-verified knowledge for the Media Lake platform. Claims identify their source files;",
        "generated sections are rebuilt from route ASTs and event JSON Schemas.",
        "",
        "# Sections",
        "",
    ]
    for directory, heading in SECTIONS.items():
        if directory not in counts or not published(ROOT / directory):
            continue
        noun = "document" if counts[directory] == 1 else "documents"
        lines.append(
            f"* [{heading}]({directory}/index.md) - {counts[directory]} {noun}."
        )
    lines += [
        "",
        "# Reference",
        "",
        "* [Quickstart](quickstart.md) - Where knowledge lives, what is verified how, and how it stays current.",
        "* [Glossary](GLOSSARY.md) - The canonical vocabulary: one term per concept, with the words to avoid.",
        "* [SCHEMA](SCHEMA.md) - OKF v0.2 fields and this bundle's extension keys.",
        "* [README](README.md) - Production, validation, regeneration, and maintenance workflow.",
        "",
    ]
    (ROOT / "index.md").write_text("\n".join(lines))
    print("generated indexes:", ", ".join(f"{name}={count}" for name, count in counts.items()))


if __name__ == "__main__":
    main()
