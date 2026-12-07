"""G7 — documentation split; G24 — the panel's one-line text and its translations.

G7: short description, one README per artifact with the right H1.

Three kinds of prose, three homes. This gate holds the boundaries:
``description`` is a label (≤ 200 chars); every artifact root has a ``README.md``
whose H1 is the artifact's display name (so the node reference can be generated
from it); no README lives inside a version directory.
"""

from __future__ import annotations

import re

from .common import GateResult, load_json, load_yaml
from .gates_release import Context
from .locale_paths import (
    LOCALIZED_FAMILIES,
    MANIFEST_LOCALES,
    block_text_paths,
    is_capped_path,
    node_text_paths,
)

DESCRIPTION_CAP = 200
#: The one-line texts of the node settings panel (summary, help, a "Not used" reason, a
#: derived reason, a failure sentence) in every language.
HELP_CAP = 90


def _display_name_and_description(version) -> tuple[str | None, str]:
    path = version.manifest
    data = load_json(path) if path.suffix == ".json" else load_yaml(path)
    if not isinstance(data, dict):
        return None, ""
    if version.family == "node":
        return data.get("title"), data.get("description") or ""
    if version.family in ("resource", "package", "model"):
        md = data.get("metadata") or {}
        return md.get("name"), md.get("description") or ""
    return data.get("name"), data.get("description") or ""


def gate_g7_docs(ctx: Context) -> GateResult:
    result = GateResult(
        "G7",
        "description ≤ 200 chars; README.md at every artifact root with H1 == display name",
    )
    for artifact in ctx.artifacts:
        result.checked += 1
        newest = artifact.versions[-1]
        name = None
        for version in artifact.versions:
            if not version.manifest.is_file():
                continue
            try:
                n, description = _display_name_and_description(version)
            except Exception:  # noqa: BLE001 — G1 reports parse errors
                continue
            if version is newest:
                name = n
            flat = " ".join(description.split())
            if len(flat) > DESCRIPTION_CAP:
                result.add(
                    version.manifest,
                    f"description is {len(flat)} chars (cap {DESCRIPTION_CAP}); move the long form to README.md",
                )
            if (version.dir / "README.md").is_file():
                result.add(
                    version.dir / "README.md",
                    "README belongs at the artifact root, not in a version directory",
                )
        readme = artifact.readme
        if not readme.is_file():
            result.add(artifact.root, "missing README.md at the artifact root")
            continue
        text = readme.read_text(encoding="utf-8")
        m = re.match(r"\s*# (.+?)\s*$", text.splitlines()[0] if text.strip() else "")
        if not m:
            result.add(readme, "README must start with an H1")
        elif name and m.group(1).strip() != name.strip():
            result.add(readme, f"H1 {m.group(1)!r} != display name {name!r}")
        if len(text.strip()) < 40:
            result.add(readme, "README is effectively empty")
    return result


def gate_g13_doc_coverage(ctx: Context) -> GateResult:
    """G13 — every node has a page in the generated reference (the generator covers the tree)."""
    from .common import REPO_ROOT  # noqa: PLC0415

    result = GateResult("G13", "every node appears in the generated node reference")
    ref = REPO_ROOT / "frontend" / "user-guide" / "10-node-reference"
    for artifact in ctx.artifacts:
        if artifact.family != "node":
            continue
        result.checked += 1
        page = ref / f"{artifact.artifact_id}.md"
        if not page.is_file():
            result.add(page, "no reference page; run `make gen-docs`")
    return result


# ---------------------------------------------------------------------------
# G24 — presentation: the one-line texts and their translations
# ---------------------------------------------------------------------------

#: Inline code is the one markdown a help line may carry; these are the others.
_MARKDOWN = re.compile(r"\*\*|__|~~|\]\(|^\s*(#|>|[-*+]\s)")
_INLINE_CODE = re.compile(r"`[^`]*`")
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+\S")


def check_line(path: str, text: str) -> list[str]:
    """A one-line text: no line break, at most ``HELP_CAP`` flattened, no markdown but code."""
    problems: list[str] = []
    if "\n" in text or "\r" in text:
        problems.append(f"{path}: one line only")
    flat = " ".join(text.split())
    if len(flat) > HELP_CAP:
        problems.append(f"{path}: {len(flat)} chars (cap {HELP_CAP})")
    if _MARKDOWN.search(_INLINE_CODE.sub("", flat)):
        problems.append(f"{path}: no markdown other than `inline code`")
    return problems


def check_presentation(manifest: dict) -> list[str]:
    """The English one-line texts of one node version, and its summary against its title."""
    problems: list[str] = []
    for path, text in node_text_paths(manifest).items():
        if is_capped_path(path):
            problems.extend(check_line(path, text))
    summary, title = manifest.get("summary"), manifest.get("title")
    if (
        isinstance(summary, str)
        and isinstance(title, str)
        and " ".join(summary.split()).casefold() == " ".join(title.split()).casefold()
    ):
        problems.append("summary: repeats the title; say what the node does")
    return problems


def check_locale(english: dict[str, str], translated: object, locale: str) -> list[str]:
    """One ``locales/<locale>.json`` against the English paths its directory holds."""
    if not isinstance(translated, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in translated.items()
    ):
        return [f"{locale}: a flat object from a text path to a string"]
    problems: list[str] = []
    for path in english:
        if not translated.get(path, "").strip():
            problems.append(f"{locale}: {path} is not translated")
    for path, text in translated.items():
        if path not in english:
            problems.append(f"{locale}: {path} names no text in this version")
        elif is_capped_path(path):
            problems.extend(f"{locale}: {p}" for p in check_line(path, text))
    return problems


def _heading_levels(markdown: str) -> list[int]:
    levels: list[int] = []
    fenced = False
    for line in markdown.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and (m := _HEADING.match(line)):
            levels.append(len(m.group(1)))
    return levels


def check_readme_translation(english: str, translated: str, locale: str) -> list[str]:
    """A ``README.<locale>.md`` has the headings of ``README.md``, level for level."""
    want, got = _heading_levels(english), _heading_levels(translated)
    if want != got:
        return [
            f"README.{locale}.md: headings {got} do not match README.md {want} (one per heading, same levels)"
        ]
    return []


def _release_notes(version) -> str | None:
    path = version.dir / "release.yaml"
    if not path.is_file():
        return None
    try:
        data = load_yaml(path)
    except Exception:  # noqa: BLE001 — G1 reports parse errors
        return None
    return data.get("notes") if isinstance(data, dict) else None


def _presets(version) -> list[dict]:
    out: list[dict] = []
    for path in sorted((version.dir / "presets").glob("*.json")):
        try:
            data = load_json(path)
        except ValueError:
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def _check_locales(result: GateResult, version, english: dict[str, str]) -> None:
    """Every app locale's file in one version directory, against its English text."""
    locales_dir = version.dir / "locales"
    if locales_dir.is_dir():
        for path in sorted(locales_dir.iterdir()):
            if path.suffix != ".json" or path.stem not in MANIFEST_LOCALES:
                result.add(
                    path,
                    f"not a locale file; expected one of {list(MANIFEST_LOCALES)} as <locale>.json",
                )
    for locale in MANIFEST_LOCALES:
        path = locales_dir / f"{locale}.json"
        if not path.is_file():
            result.add(path, "missing; a version that translates translates every app locale")
            continue
        try:
            translated = load_json(path)
        except ValueError as exc:
            result.add(path, f"unreadable: {exc}")
            continue
        for problem in check_locale(english, translated, locale):
            result.add(path, problem)


def _english_text(version, manifest: dict) -> dict[str, str]:
    if version.family == "block":
        return block_text_paths(manifest, _release_notes(version))
    return node_text_paths(manifest, _presets(version), _release_notes(version))


def gate_g24_presentation(ctx: Context) -> GateResult:
    result = GateResult(
        "G24",
        f"panel text one line ≤ {HELP_CAP} chars; locale files match their version's text",
    )
    for artifact in ctx.artifacts:
        if artifact.family not in ("node", "block"):
            continue
        # A localized family translates every version; elsewhere, a version translates
        # once it has a locales/ directory, and the README follows.
        required = artifact.family in LOCALIZED_FAMILIES
        localized = required
        for version in artifact.versions:
            if not version.manifest.is_file():
                continue
            try:
                manifest = load_json(version.manifest)
            except ValueError:
                continue  # G1 reports unreadable files
            if not isinstance(manifest, dict):
                continue
            result.checked += 1
            if artifact.family == "node":
                for problem in check_presentation(manifest):
                    result.add(version.manifest, problem)
            if not required and not (version.dir / "locales").is_dir():
                continue
            localized = True
            _check_locales(result, version, _english_text(version, manifest))
        readme = artifact.readme
        for locale in MANIFEST_LOCALES:
            translation = artifact.root / f"README.{locale}.md"
            if not translation.is_file():
                if localized:
                    result.add(translation, f"missing; the {artifact.family} has locale files")
                continue
            if readme.is_file():
                for problem in check_readme_translation(
                    readme.read_text(encoding="utf-8"),
                    translation.read_text(encoding="utf-8"),
                    locale,
                ):
                    result.add(translation, problem)
    return result
