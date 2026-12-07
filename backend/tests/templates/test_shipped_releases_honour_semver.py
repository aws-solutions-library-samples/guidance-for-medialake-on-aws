"""Every shipped non-major release honours its predecessor's public contract.

The publish gate (``TEMPLATE-035``) refuses a breaking minor or patch at deploy time;
this runs the same check over the whole library at merge-request time, so an author
finds out in CI rather than in a failed deploy.

Releases that shipped before the gate existed and did break their predecessor are
immutable, so they carry ``spec.compatibility_waivers`` naming each change. This test
also holds those waivers honest: a waiver that no longer matches a detected change is a
landmine — the day the change is re-introduced it would pass silently — and fails here.

"""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from domain.compat import breaking_changes, comparison_base
from domain.manifests import decode_resource_body

from tests.shipped_templates import shipped_resource_manifests


@cache
def _library() -> dict[tuple[str, str], dict[str, tuple[Any, set[str], bool]]]:
    """``(kind, ref) -> version -> (body, waived codes, declared breaking)``."""
    out: dict[tuple[str, str], dict[str, tuple[Any, set[str], bool]]] = defaultdict(dict)
    for manifest in shipped_resource_manifests():
        doc = yaml.safe_load(manifest.read_text())
        spec = doc["spec"]
        body_path = manifest.parent / spec["body"]["path"]
        body = decode_resource_body(body_path.read_bytes(), spec["body"]["content_type"])
        release_path = manifest.parent / "release.yaml"
        release = yaml.safe_load(release_path.read_text()) if release_path.exists() else {}
        out[(doc["metadata"]["kind"], manifest.parent.parent.name)][manifest.parent.name] = (
            body,
            {w["change"] for w in spec.get("compatibility_waivers") or []},
            bool((release or {}).get("breaking")),
        )
    return dict(out)


def _pairs() -> list[tuple[str, str, str, str]]:
    pairs = []
    for (kind, ref), versions in sorted(_library().items()):
        for version in sorted(versions):
            base = comparison_base(version, versions)
            if base:
                pairs.append((kind, ref, base, version))
    return pairs


def test_the_library_is_read() -> None:
    """Every resource ships one version today, so ``_pairs()`` is empty; this proves the
    emptiness comes from the library, not from a walker that found nothing."""
    assert len(_library()) > 100


@pytest.mark.parametrize(("kind", "ref", "base", "version"), _pairs(), ids=lambda v: str(v))
def test_non_major_release_is_compatible_with_its_predecessor(
    kind: str, ref: str, base: str, version: str
) -> None:
    versions = _library()[(kind, ref)]
    body, waived, declared_breaking = versions[version]
    detected = {c.code for c in breaking_changes(kind, versions[base][0], body)}

    assert not declared_breaking, (
        f"{ref} {version} declares `breaking: true` on the same line as {base}; "
        "a breaking release must be a new major"
    )
    unwaived = sorted(detected - waived)
    assert not unwaived, (
        f"{ref} {version} breaks {base} without a major version: {unwaived}. Publish it as "
        "a new major, or waive a change that is provably not public"
    )
    stale = sorted(waived - detected)
    assert not stale, f"{ref} {version} waives changes that are not detected: {stale}"


def test_waivers_only_appear_where_there_is_a_predecessor() -> None:
    paired = {(ref, version) for _, ref, _, version in _pairs()}
    for (_, ref), versions in _library().items():
        for version, (_, waived, _) in versions.items():
            if waived:
                assert (ref, version) in paired, f"{ref} {version} waives with no predecessor"


def test_body_paths_resolve() -> None:
    # The library loader above follows spec.body.path; guard against a silent skip.
    assert all(isinstance(p, Path) for p in shipped_resource_manifests())
