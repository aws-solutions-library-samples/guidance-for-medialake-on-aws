"""Read an extension version's ``locales/*.json`` and an artifact's ``README.<locale>.md``.

Shared by the node, preset and block seeders: one reader, so every family
refuses a malformed locale file the same way.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_LOCALE_FILE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


def load_translations(version_dir: Path) -> dict[str, dict[str, str]]:
    """``{locale: {path: text}}`` from ``locales/<locale>.json`` in a version directory.

    A file that is not a flat object of strings is a seed error naming the file: the
    gate (G24) refuses it in CI, and a deploy must not quietly serve half a locale.
    """
    out: dict[str, dict[str, str]] = {}
    locales_dir = version_dir / "locales"
    if not locales_dir.is_dir():
        return out
    for path in sorted(locales_dir.glob("*.json")):
        if not _LOCALE_FILE.match(path.stem):
            raise ValueError(f"{path}: a locale file is named <locale>.json, like fr.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data.items()
        ):
            raise ValueError(f"{path}: a locale file is a flat object of strings")
        out[path.stem] = data
    return out


def version_translations(translations: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """The locale files without ``presets.*``, which go onto the preset rows instead."""
    return {
        locale: {k: v for k, v in entries.items() if not k.startswith("presets.")}
        for locale, entries in translations.items()
    }


def load_readme_translations(node_root: Path) -> dict[str, str]:
    """``{locale: markdown}`` from ``README.<locale>.md`` at the node root."""
    out: dict[str, str] = {}
    for path in sorted(node_root.glob("README.*.md")):
        locale = path.name[len("README.") : -len(".md")]
        if _LOCALE_FILE.match(locale):
            out[locale] = path.read_text(encoding="utf-8")
    return out
