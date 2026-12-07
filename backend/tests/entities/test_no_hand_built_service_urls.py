"""No caller may hand-build a cross-service URL by pasting the stage onto the base.

`PLATFORM_API_BASE_URL` **already carries the `/v1` stage** — verified on a real
deployment: ``https://f6g7h8i9j0.execute-api.us-east-1.amazonaws.com/v1/``. So
``f"{base_url}/v1/schemas/..."`` produces ``/v1/v1/schemas/...``, which API Gateway
answers with **403 before the authorizer runs**. Every one of these callers is
deliberately fail-closed, so that 403 arrives as "the service is unavailable" and the
feature silently degrades. Confirmed live: ``/v1/schemas/capabilities`` -> 200,
``/v1/v1/schemas/capabilities`` -> 403.

This shipped in FOUR separate gateways at once — the entity view composer, the entity
type authority, the schema validator's cold path, and the read-plane capabilities
gateway — and every unit test passed, because each fixture set a base URL with **no
stage**. A stageless base makes a hand-built path and `service_url` produce the same
string; a staged one makes them differ. The fixtures have been corrected, and this scan
exists so the next hand-built URL fails here rather than degrading in production.

`service_url(ServicePaths.X, "sub/path")` is the only sanctioned construction: it owns
the stage question in one place.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src"

#: An f-string that pastes a version stage straight onto an interpolated base.
#: Matches `f"{base_url}/v1/...`, `f"{base}/v1/...`, `f"{get_base_url()}/v1/...`.
_HAND_BUILT = re.compile(r"\{[^}]*base[^}]*\}\s*/v\d+/", re.IGNORECASE)


def _fstring_sources(tree: ast.AST, source: str) -> list[tuple[int, str]]:
    """Every f-string in the module, as ``(lineno, source text)``.

    AST-based rather than line-based on purpose: four modules *document* this bug in
    their docstrings, and a line scan flags the explanation as the offence. A docstring
    is a plain ``Constant``; only a real f-string is a ``JoinedStr``, so parsing keeps
    prose out of the result without maintaining a list of exceptions.
    """
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            text = ast.get_source_segment(source, node) or ""
            out.append((node.lineno, text))
    return out


#: Directory names that are not first-party source. `backend/src` contains three
#: virtualenvs — `auth/custom_authorizer/.venv`, `websocket_transport/.venv` and
#: `notifications/.venv`, for the sub-packages the CI script runs as their own suites —
#: and they hold ~14,085 of the ~15,446 `*.py` files under that tree.
#:
#: Skipping them is a CORRECTNESS fix before it is a speed one. This guard asserts a
#: Media Lake convention; a third-party library that happens to write
#: `f"{base_url}/v1/..."` is not an offence anyone here can fix, and the failure would
#: name a file in site-packages. It is also what made the test take ~60s against a
#: 120s per-domain timeout, so it failed intermittently under parallel load — a flaky
#: red that reads as a real one.
_NOT_SOURCE = frozenset({"__pycache__", ".venv", "site-packages", "node_modules", ".tox"})


def _offenders() -> list[str]:
    hits: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        if _NOT_SOURCE & set(path.parts):
            continue
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:  # pragma: no cover — a file that cannot parse is not our concern
            continue
        for lineno, text in _fstring_sources(tree, source):
            if _HAND_BUILT.search(text):
                hits.append(f"{path.relative_to(_SRC)}:{lineno}: {text.strip()[:110]}")
    return hits


class TestNoHandBuiltStagePaths:
    def test_no_module_pastes_the_stage_onto_a_base_url(self):
        found = _offenders()
        assert found == [], (
            "These build a cross-service URL by pasting the stage onto an interpolated "
            "base. `PLATFORM_API_BASE_URL` already ends in `/v1`, so the result doubles "
            "the stage and API Gateway returns 403 ahead of the authorizer — which a "
            "fail-closed caller reports as 'unavailable'. Use "
            "`service_url(ServicePaths.X, 'sub/path')`.\n  " + "\n  ".join(found)
        )

    def test_the_scan_actually_covers_first_party_source(self):
        """A guard that scans nothing passes for the wrong reason.

        ``_NOT_SOURCE`` excludes three in-tree virtualenvs, and an over-broad entry there
        would silently reduce this suite to scanning zero modules — green, and vacuous.
        So assert the scan still reaches real source, and that none of what it reaches is
        the vendored code the exclusion exists to drop.
        """
        scanned = [p for p in _SRC.rglob("*.py") if not _NOT_SOURCE & set(p.parts)]
        assert len(scanned) > 500, f"only {len(scanned)} modules scanned — exclusion too broad"
        assert not any(".venv" in p.parts or "site-packages" in p.parts for p in scanned)
        # And the tree it is meant to police is genuinely represented.
        assert any(p.parts[-2:][0] == "domain" for p in scanned)

    @pytest.mark.parametrize(
        "sample",
        [
            'url = f"{base_url}/v1/models/invoke"',
            'f"{base}/v1/schemas/capabilities"',
            'f"{get_base_url()}/v2/things"',
        ],
    )
    def test_the_detector_catches_the_shape_it_is_meant_to(self, sample):
        """A guard that cannot fail is not a guard — pin the pattern itself."""
        assert _HAND_BUILT.search(sample)

    @pytest.mark.parametrize(
        "sample",
        [
            'url = service_url(ServicePaths.MODELS, "/invoke")',
            'f"{service_url(ServicePaths.SCHEMAS, name)}?{query}"',
            'f"{base_url}/schemas/capabilities"',  # no stage pasted on
        ],
    )
    def test_the_detector_does_not_flag_the_sanctioned_forms(self, sample):
        assert not _HAND_BUILT.search(sample)
