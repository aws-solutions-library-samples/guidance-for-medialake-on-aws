"""Every s3-copy usage in a shipped template must describe the bytes it copies.

The Default Video Pipeline registered its JPEG poster frame as ``kind=video,
format=mp4`` at a key named ``proxy.mp4``. Nothing was broken in the node and
nothing was broken in the template on its own: the template declared
``contentType: image/jpeg`` and left the shaping knobs alone, and the node's
defaults were constants describing a different caller's payload. The mislabel
lived in the SEAM, which is why neither side's tests saw it, and it survived until
someone read an object listing by hand.

This closes the seam repo-wide. For every s3-copy node in every shipped template it
resolves the configuration exactly as the deployed handler would — same functions,
imported from the node, not reimplemented — and asserts the resulting component does
not contradict the Content-Type the template itself declared.

Scope note: only OBJECT mode is checked. Prefix mode ignores the shaping knobs
entirely and synthesizes ``webvtt``/``frame_sequence`` components from the actual
copied keys, so the video pipeline's ``scrub_copy`` was never affected — a first pass
of this audit flagged it and was wrong.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
NODE_DIR = REPO / "extensions/nodes/s3-copy"
TEMPLATES = REPO / "extensions/templates/resources/pipelines"


def _load_handler(version_dir: Path) -> Any:
    """Import a node's handler under a unique module name.

    Every node ships a top-level ``handler`` module and Python caches that name, so
    a plain import would bind this suite to whichever node happened to load first.
    """
    path = version_dir / "src" / "handler.py"
    name = f"_s3copy_{version_dir.name.replace('.', '_')}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _usages() -> list[tuple[str, str, dict[str, Any], Path]]:
    """(template/version, alias, configuration, node version dir) per s3-copy node.

    Only the newest version of each template is checked: older bodies are frozen
    history that will never be instantiated again, and several predate the knobs.
    """
    newest: dict[str, Path] = {}
    for body in TEMPLATES.glob("*/*/body.json"):
        name = body.parent.parent.name
        if name not in newest or _ver(body.parent.name) > _ver(newest[name].parent.name):
            newest[name] = body

    found = []
    for body in sorted(newest.values()):
        data = json.loads(body.read_text())
        for node in data.get("nodes") or []:
            if node.get("nodeType") != "s3-copy":
                continue
            version_dir = NODE_DIR / str(node.get("version"))
            if not (version_dir / "src" / "handler.py").exists():
                pytest.fail(
                    f"{body.parent.parent.name} pins s3-copy {node.get('version')!r}, "
                    "which is not in the repo"
                )
            found.append(
                (
                    f"{body.parent.parent.name}/{body.parent.name}",
                    str(node.get("alias")),
                    node.get("configuration") or {},
                    version_dir,
                )
            )
    return found


def _ver(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in text.split("."))
    except ValueError:
        return (0,)


USAGES = _usages()


def test_the_audit_actually_found_usages() -> None:
    """Guard against a key rename turning this whole module into a no-op."""
    assert USAGES, (
        "no s3-copy usages found in any template — if 'nodeType' was renamed, this "
        "audit is silently passing and the seam is unguarded again."
    )


@pytest.mark.parametrize(
    "template,alias,config,version_dir",
    USAGES,
    ids=[f"{t.split('/')[0]}:{a}" for t, a, _c, _v in USAGES],
)
def test_object_mode_usage_registers_what_it_copies(
    template: str, alias: str, config: dict[str, Any], version_dir: Path
) -> None:
    handler = _load_handler(version_dir)

    if (config.get("copyMode") or "object") != "object":
        pytest.skip("prefix mode: components are synthesized from the copied keys")

    content_type = config.get("contentType") or handler.DEFAULT_CONTENT_TYPE
    dest_filename = config.get("destFilename") or handler._default_dest_filename(content_type)

    try:
        kind, fmt = handler._resolve_component_identity(config, content_type, dest_filename)
    except ValueError as exc:
        pytest.fail(
            f"{template} node {alias!r} would fail at runtime: {exc}\n"
            "Fix the template's configuration — the node is refusing to register a "
            "component that contradicts itself."
        )

    implied = handler._kind_from_content_type(content_type)
    assert implied is None or kind == implied, (
        f"{template} node {alias!r} registers kind={kind!r} for contentType={content_type!r}"
    )

    ext = handler._extension_of(dest_filename)
    plausible = handler._EXTENSION_PLAUSIBLE_KINDS.get(ext or "")
    assert plausible is None or kind in plausible, (
        f"{template} node {alias!r} writes kind={kind!r} to {dest_filename!r}"
    )
    assert fmt, f"{template} node {alias!r} resolved an empty component format"


def test_the_poster_frame_is_registered_as_an_image() -> None:
    """The specific defect, named, so a regression is unambiguous rather than a
    generic audit failure."""
    poster = [
        (cfg, vd)
        for tpl, alias, cfg, vd in USAGES
        if alias == "poster_copy" and tpl.startswith("default-video-pipeline/")
    ]
    assert poster, "default-video-pipeline no longer has a poster_copy node"
    config, version_dir = poster[0]
    handler = _load_handler(version_dir)

    content_type = config.get("contentType") or handler.DEFAULT_CONTENT_TYPE
    dest_filename = config.get("destFilename") or handler._default_dest_filename(content_type)
    kind, fmt = handler._resolve_component_identity(config, content_type, dest_filename)

    assert (kind, fmt) == ("image", "jpeg"), (
        f"poster frame registers as kind={kind!r} format={fmt!r}"
    )
    assert not dest_filename.endswith(".mp4"), (
        f"poster frame would be stored at {dest_filename!r} — a JPEG at a video key is "
        "the original defect; it renders only because Content-Type saves it."
    )
