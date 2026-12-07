"""Every purpose crossing a boundary must be a canonical ``type/subtype``.

Why this is a guardrail rather than a unit test
-----------------------------------------------
``domain.purposes`` is a CLOSED vocabulary: ``Purpose.parse`` rejects anything not in
``_REGISTRY``, and there is deliberately **no** runtime mapping from the flat spellings
it replaced. The table in that module's docstring (``viewing_proxy -> proxy/viewing``,
...) is a migration reference for humans, not code.

That makes a stale flat spelling a silent, deferred failure rather than a compile error,
and it fails in two different ways depending on which side of the boundary it sits on:

* **Written** — a node calling ``register_representation(purposes=["viewing_proxy"])``
  raises ``UnknownPurposeError``, which is NOT a subclass of ``PurposeForbiddenError``
  and so is not caught by ``register_representation.py``: the caller gets an uncaught
  500 rather than a 422 naming the bad purpose.
* **Read** — a node RANKING or MATCHING stored purposes against a flat spelling simply
  never matches. Nothing raises. ``external-sfn-step._rank`` did exactly this: every
  representation scored equal-worst, its sort degraded to a no-op, and it staged
  whichever representation the Asset Service returned first — a thumbnail or a proxy
  just as readily as the source bytes the external step existed to receive.

Both were live in shipped nodes, found together during a proxy-trigger investigation:
``mediaconvert-submit`` 2.0.0/2.1.0/2.2.0 wrote three flat purposes, and
``external-sfn-step`` 1.0.0/1.1.0 read three. Neither had a test that would have
noticed, because neither shipped pipeline exercised the affected leg.

What is deliberately NOT flagged
--------------------------------
``kind: "audio_stem"`` / ``"proxy_video"`` / ``"frame_sequence"`` in
``mediaconvert-submit``'s output plan, manifest enums and presets are that node's
INTERNAL plan-entry vocabulary. They collide with purpose names by coincidence of
wording and are not purposes, so matching on the bare token would produce noise that
trains people to ignore this test. Only purpose-bearing POSITIONS are checked.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

# parents[3] is the repository root (backend/tests/guardrails/<file>).
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "extensions/nodes"
TEMPLATES = REPO_ROOT / "extensions/templates/resources/pipelines"
CONNECTORS = REPO_ROOT / "extensions/connectors"

#: The closed registry, mirrored from ``backend/src/assets/domain/purposes.py``.
#: Kept as a literal rather than imported: the assets domain is a separate Lambda
#: package that this guardrail must not need on ``sys.path`` to run, and a mirror that
#: drifts is caught by :func:`test_the_mirror_matches_the_registry` below.
CANONICAL: frozenset[str] = frozenset(
    {
        "source/original",
        "master/preservation",
        "master/mezzanine",
        "master/audio",
        "proxy/viewing",
        "proxy/editing",
        "proxy/web",
        "proxy/audio",
        "proxy/reframe",
        "stem/audio",
        "still/poster",
        "still/thumbnail",
        "still/filmstrip",
        "text/caption",
        "text/transcript",
        "analysis/speech",
        "analysis/audio",
    }
)

#: Bare types are legal in an ``accepts`` list only, where ``expand_accepts`` treats
#: them as "every subtype of this type, in registry order". They are never legal as a
#: STORED purpose.
BARE_TYPES: frozenset[str] = frozenset(
    {"source", "master", "proxy", "stem", "still", "text", "analysis"}
)

#: The flat spellings the registry replaced, plus the two bare words the attach paths
#: used to send. Every one of these parses as nothing.
LEGACY: frozenset[str] = frozenset(
    {
        "source_original",
        "original",
        "viewing_proxy",
        "editing_proxy",
        "web_preview",
        "audio_stem",
        "scrub_filmstrip",
        "thumbnail",
        "mezzanine",
        "derived",
    }
)

#: A ``purposes = [...]`` / ``purposes=[...]`` assignment whose right-hand side is a
#: LITERAL list of strings. This is the WRITE boundary — whatever is in that list is sent
#: to the Asset Service verbatim (``medialake_node_core.assets.register_representation``
#: does not normalise).
#:
#: Restricted to literals on purpose. A looser ``\[([^\]]*)\]`` also matches the
#: comprehension ``purposes = [str(p).lower() for p in (rep.get("purposes") or [])]`` and
#: reports the *key* ``"purposes"`` as a bad purpose — a false positive that would make
#: this test something people learn to override. A non-literal right-hand side is a
#: variable, and the literal that fed it is caught wherever it is defined.
_PURPOSE_ASSIGN = re.compile(
    r"purposes\s*=\s*\[\s*((?:\"[^\"]*\"|'[^']*')(?:\s*,\s*(?:\"[^\"]*\"|'[^']*'))*)\s*,?\s*\]"
)

#: A tuple/list of candidate purposes being ranked or matched against STORED purposes.
#: This is the READ boundary, and the one that fails silently.
_PURPOSE_MATCH = re.compile(
    r"(?:in\s+|enumerate\(\s*)\(\s*((?:\"[a-z_/]+\"|'[a-z_/]+')(?:\s*,\s*(?:\"[a-z_/]+\"|'[a-z_/]+'))*)\s*,?\s*\)"
)

_STRING = re.compile(r"[\"']([^\"']*)[\"']")


def _python_sources(root: pathlib.Path) -> list[pathlib.Path]:
    if not root.exists():
        return []
    return [
        p
        for p in root.rglob("*.py")
        if not any(part in {"__pycache__", ".venv", "tests", "test"} for part in p.parts)
    ]


def _rel(path: pathlib.Path) -> str:
    return str(path.relative_to(REPO_ROOT))


def test_the_mirror_matches_the_registry() -> None:
    """``CANONICAL`` above must equal the shipped registry.

    A mirror is only safe if drift is caught. Parsed out of the source rather than
    imported so this guardrail stays runnable from any suite's working directory.
    """
    src = (REPO_ROOT / "backend/src/assets/domain/purposes.py").read_text(encoding="utf-8")
    body = src.split("_REGISTRY: dict[Purpose, PurposeSpec] = dict(", 1)[1].split("\n)", 1)[0]
    found = {
        f"{m.group(1)}/{m.group(2)}"
        for m in re.finditer(r"_spec\(PurposeType\.(\w+),\s*\"([\w-]+)\"", body)
    }
    found = {f"{t.lower()}/{s}" for t, s in (f.split("/") for f in found)}
    assert found == set(CANONICAL), (
        "The purpose registry changed but this guardrail's mirror did not.\n"
        f"  only in registry: {sorted(found - set(CANONICAL))}\n"
        f"  only in mirror:   {sorted(set(CANONICAL) - found)}"
    )


@pytest.mark.parametrize("root", [NODES, CONNECTORS], ids=["nodes", "connectors"])
def test_no_legacy_purpose_is_written(root: pathlib.Path) -> None:
    """A ``purposes=[...]`` assignment must contain only canonical purposes.

    This is the write boundary. A flat spelling here is an uncaught 500 on the first
    registration, which is how ``mediaconvert-submit`` shipped three of them.
    """
    offenders: list[str] = []
    for path in _python_sources(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in _PURPOSE_ASSIGN.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            for value in _STRING.findall(match.group(1)):
                if value and value not in CANONICAL:
                    verdict = "legacy flat spelling" if value in LEGACY else "not in the registry"
                    offenders.append(f"{_rel(path)}:{line}: {value!r} — {verdict}")

    assert not offenders, (
        "Purposes written to the Asset Service must be canonical 'type/subtype'.\n"
        "Purpose.parse rejects anything else and UnknownPurposeError is not caught by\n"
        "register_representation.py, so this surfaces as a 500, not a 422:\n  "
        + "\n  ".join(offenders)
    )


@pytest.mark.parametrize("root", [NODES, CONNECTORS], ids=["nodes", "connectors"])
def test_no_legacy_purpose_is_matched(root: pathlib.Path) -> None:
    """A tuple of purposes compared against STORED purposes must be canonical.

    This is the read boundary and the dangerous one: a flat spelling here raises
    nothing, it just never matches, so a preference order silently becomes arbitrary.
    Only tuples that already look like purposes (at least one canonical or legacy
    member) are considered, so unrelated string tuples are left alone.
    """
    offenders: list[str] = []
    for path in _python_sources(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in _PURPOSE_MATCH.finditer(text):
            values = [v for v in _STRING.findall(match.group(1)) if v]
            if not values:
                continue
            looks_like_purposes = any(v in CANONICAL or v in LEGACY for v in values)
            if not looks_like_purposes:
                continue
            line = text.count("\n", 0, match.start()) + 1
            for value in values:
                if value not in CANONICAL and value not in BARE_TYPES:
                    offenders.append(f"{_rel(path)}:{line}: {value!r}")

    assert not offenders, (
        "These candidates are compared against STORED purposes, which are canonical\n"
        "'type/subtype'. A legacy spelling here never matches and never errors — the\n"
        "preference order silently degrades to 'whatever came back first':\n  "
        + "\n  ".join(offenders)
    )


def test_no_legacy_purpose_in_any_template() -> None:
    """Every purpose-bearing field in every pipeline template version must be canonical.

    All versions, not just the latest: an older version stays instantiable, so a bad
    purpose in one is a pipeline that deploys and then fails at run time.
    """
    offenders: list[str] = []

    def walk(node: object, path: str, origin: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if "purpose" in key.lower():
                    for item in value if isinstance(value, list) else [value]:
                        if isinstance(item, str) and item and item not in CANONICAL:
                            allowed = key.lower() == "accepts" and item in BARE_TYPES
                            if not allowed:
                                offenders.append(f"{origin}: {path}.{key} = {item!r}")
                walk(value, f"{path}.{key}", origin)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]", origin)

    for body in sorted(TEMPLATES.glob("*/*/body.json")):
        walk(json.loads(body.read_text(encoding="utf-8")), "", _rel(body))

    assert not offenders, "Non-canonical purposes in pipeline templates:\n  " + "\n  ".join(
        offenders
    )
