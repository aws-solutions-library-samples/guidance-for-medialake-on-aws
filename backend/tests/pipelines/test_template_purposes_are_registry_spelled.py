"""Every purpose in a shipped pipeline template must parse via the purpose registry.

The registry moved to `type/subtype` and there is NO alias for the flat spelling it
replaced — `parse_purposes(["source_original"])` raises `UnknownPurposeError`. So a
flat value surviving in shipped template config is a node configuration that cannot
resolve, and nothing catches it until a pipeline built from that template runs.

That is how it was found: `Default-Image-Pipeline`'s `write_technical_metadata` node
carried `updateRepresentation.purpose: "source_original"` and failed the run with
"No representation found for asset ... with purpose 'source_original'". 135 values
across 47 template bodies were still flat — the registry migration updated the code
and the node manifests but not the templates that configure them.

Validated against the REAL registry in `assets/domain/purposes`, never a copy of the
list. A copy is how the two drift.

NOTE on `accepts`: a trigger node's `configuration.accepts` is an ASSET TYPE list
(`image`, `video`), a different namespace that happens to share its key name with
`consumes.accepts` in a node manifest. Only keys containing "purpose" are checked
here; feeding asset types to the purpose parser reports failures that are not real.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from assets.domain.purposes import UnknownPurposeError, parse_purposes

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATES_DIR = _REPO_ROOT / "extensions" / "templates"

_BODIES = sorted(_TEMPLATES_DIR.rglob("body.json"))

#: The flat spellings the registry replaced, and what each became. Present so a
#: failure can say what the value should be instead of only that it is wrong.
_RETIRED_SPELLINGS = {
    "source_original": "source/original",
    "original": "source/original",
    "master": "master/preservation",
    "mezzanine": "master/mezzanine",
    "viewing_proxy": "proxy/viewing",
    "editing_proxy": "proxy/editing",
    "web_preview": "proxy/web",
    "audio_stem": "stem/audio",
    "thumbnail": "still/thumbnail",
    "scrub_filmstrip": "still/filmstrip",
}


def _is_purpose_key(key: str) -> bool:
    return "purpose" in key.lower()


def _purpose_values(obj: Any, path: str = "") -> list[tuple[str, str]]:
    """Every (json_path, value) sitting under a purpose-named key."""
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            here = f"{path}.{key}" if path else key
            if _is_purpose_key(key):
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str) and item:
                        out.append((here, item))
            out += _purpose_values(value, here)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            out += _purpose_values(value, f"{path}[{index}]")
    return out


def _template_name(body: Path) -> str:
    return f"{body.parent.parent.name}/{body.parent.name}"


def test_template_bodies_were_found() -> None:
    """Guard against the glob matching nothing and the suite passing vacuously."""
    assert _BODIES, f"no template body.json found under {_TEMPLATES_DIR}"


@pytest.mark.parametrize("body", _BODIES, ids=lambda p: _template_name(p))
def test_every_template_purpose_parses(body: Path) -> None:
    data = json.loads(body.read_text())

    failures: list[str] = []
    for json_path, value in _purpose_values(data):
        try:
            parse_purposes([value])
        except UnknownPurposeError as exc:
            hint = _RETIRED_SPELLINGS.get(value)
            suggestion = f" — use {hint!r}" if hint else ""
            failures.append(f"{json_path} = {value!r}{suggestion}  ({exc})")

    assert not failures, (
        f"{_template_name(body)} configures purposes the registry rejects, so a "
        "pipeline built from this template cannot resolve them at runtime:\n  "
        + "\n  ".join(failures)
    )


def test_no_template_carries_a_retired_flat_spelling() -> None:
    """Stated as a direct prohibition, so the failure names the migration."""
    offenders: list[str] = []
    for body in _BODIES:
        data = json.loads(body.read_text())
        for json_path, value in _purpose_values(data):
            if value in _RETIRED_SPELLINGS:
                offenders.append(
                    f"{_template_name(body)} {json_path} = {value!r} "
                    f"-> {_RETIRED_SPELLINGS[value]!r}"
                )

    assert not offenders, (
        "shipped templates still use the flat purpose spelling the registry "
        "replaced:\n  " + "\n  ".join(offenders)
    )
