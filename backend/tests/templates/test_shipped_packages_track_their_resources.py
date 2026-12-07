"""A shipped package's resource range must have its FLOOR on the newest shipped version.

This is the PACKAGE analogue of extlint G14, which enforces the same property one level
down — no shipped pipeline body may sit behind a node minor without a generated bump or a
declared `pin_reason` — and it compares the declared range's floor, not what the range
would resolve to today. There was no equivalent for the package -> resource edge.

WHY THE FLOOR AND NOT THE RESOLUTION, which is the whole subtlety.

A version range is resolved when the PACKAGE IS PUBLISHED, not when it is imported.
`templates/infra/publisher.py` calls `resolve_range()` over the resources available at that
moment and writes the winner into the release's `resolved_resources`;
`templates/infra/plan_loader.py` then reads `resource_version` straight off the release and
never re-resolves. The seeder skips an existing release rather than rewriting it, because a
published version is immutable. So a published release is a FROZEN SNAPSHOT of its
dependencies, publishing a fixed resource cannot change it, and a package whose newest
release predates a resource fix installs the broken resource forever.

`episodic-scene-extraction-suite` 1.0.1 is the worked example: published while pipeline
1.0.1 was newest, its registry row froze at
`resolved_resources[pipeline].resource_version == "1.0.1"` — read directly off
`TENANT#SYSTEM / PACKAGE#…#RELEASE#1.0.1`. Pipelines 1.0.2 and 1.0.3 were then published
and the package still installed 1.0.1, which fails import with PROMPTS-003. Two package
releases were spent learning this.

And here is why a "does the range resolve to the newest version?" check would be useless:
`^1.0.1` re-resolved against today's tree picks 1.0.4, so every one of those broken
manifests looks perfectly clean when read now. The staleness is not in the range's
resolution — it is in the fact that the range's FLOOR was left behind while the resource
moved on, and nothing forced a new package release at that moment. The floor is the only
part of the declaration that records what the author actually validated against.

THE LEDGER. `_KNOWN_STALE` below held the entries whose floor already trailed when this
guard was written, with the same discipline `scripts/ci/backend-domain-tests.sh` uses for
`KNOWN_FAILING`: the list may SHRINK but never GROW, and an entry that becomes fresh fails
the suite too, so it cannot quietly rot. Each was a real finding — that package installed a
superseded resource, and re-publishing could not fix it, because the seeder will not rewrite
an existing release. Every one has since been fixed by a new package release, so the ledger
is empty and every maintained package floors on the newest shipped version of each
resource it lists, or declares why not in `pin_reason`.

UNMAINTAINED PACKAGES are not checked. `extensions/templates/unmaintained.yaml` lists the
packages that stay in the repository but are never published and get no new release. A
floor one of them leaves behind installs nothing anywhere, and checking them would demand a
release of a package nobody ships every time a resource they share moves on.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

from templates.domain.semver import Version, resolve_range
from tests.shipped_templates import unmaintained_package_ids

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATES = _REPO_ROOT / "extensions" / "templates"
_RESOURCES = _TEMPLATES / "resources"
_PACKAGES = _TEMPLATES / "packages"

#: The lowest version a range admits. `^1.2.0`, `~1.2.0`, `>=1.2.0` and `1.2.0` all floor
#: at 1.2.0, which is what the author validated against.
_FLOOR = re.compile(r"(\d+\.\d+\.\d+)")

#: Package entries whose floor trails the newest shipped resource, as
#: ``{package: {resource: newest_version}}``. MAY SHRINK, NEVER GROW: an entry means that
#: package, as published, installs a superseded resource (resolution freezes at publish).
#: An entry is removed by releasing a package patch whose floor is the newest version.
#: It is empty.
_KNOWN_STALE: dict[str, dict[str, str]] = {}


def _versions(artifact: Path) -> list[str]:
    return sorted(
        (p.name for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=Version.parse,
    )


def _resource_versions() -> dict[tuple[str, str], list[str]]:
    """``{(kind, resource_id): [version, …]}`` for everything under resources/."""
    out: dict[tuple[str, str], list[str]] = {}
    for family in sorted(_RESOURCES.iterdir()):
        if not family.is_dir():
            continue
        # resources/{kind}s/ — a manifest's `kind` is the singular.
        kind = family.name[:-1] if family.name.endswith("s") else family.name
        for artifact in sorted(family.iterdir()):
            if not artifact.is_dir():
                continue
            versions = _versions(artifact)
            if versions:
                out[(kind, artifact.name)] = versions
    return out


_RESOURCE_VERSIONS = _resource_versions()


class Entry(NamedTuple):
    logical_id: str
    kind: str
    resource_ref: str
    version_range: str


def _entries(manifest: dict[str, Any]) -> list[Entry]:
    return [
        Entry(
            str(r.get("logical_id")),
            str(r.get("kind")),
            str(r.get("resource_ref")),
            str(r.get("version_range")),
        )
        for r in ((manifest.get("spec") or {}).get("resources") or [])
    ]


class Verdict(NamedTuple):
    resource_ref: str
    state: str  # "fresh" | "stale" | "broken"
    newest: str
    detail: str


def check_package_floors(
    entries: list[Entry],
    release: dict[str, Any],
    available_versions: dict[tuple[str, str], list[str]] | None = None,
) -> list[Verdict]:
    """One verdict per entry: is its floor on the newest shipped version?

    ``available_versions`` defaults to the live catalog. The reproduction class below
    passes the historical lineage instead, so what it demonstrates cannot be changed by
    a release cut years later — the property this module already wanted for its
    literals.
    """
    versions = _RESOURCE_VERSIONS if available_versions is None else available_versions
    pin_reason = str(release.get("pin_reason") or "").strip()
    out: list[Verdict] = []
    for entry in entries:
        available = versions.get((entry.kind, entry.resource_ref))
        if not available:
            out.append(
                Verdict(
                    entry.resource_ref,
                    "broken",
                    "-",
                    f"{entry.logical_id}: no versions of {entry.kind} "
                    f"{entry.resource_ref!r} are shipped, so this entry can never resolve",
                )
            )
            continue
        try:
            resolve_range(entry.version_range, available)
        except Exception as exc:  # noqa: BLE001 — the message is the finding
            out.append(
                Verdict(
                    entry.resource_ref,
                    "broken",
                    available[-1],
                    f"{entry.logical_id}: range {entry.version_range!r} resolves to "
                    f"nothing against {available} ({exc})",
                )
            )
            continue
        match = _FLOOR.search(entry.version_range)
        floor = match.group(1) if match else None
        newest = available[-1]
        if floor == newest or (floor is None and pin_reason):
            out.append(Verdict(entry.resource_ref, "fresh", newest, ""))
            continue
        if pin_reason:
            out.append(Verdict(entry.resource_ref, "fresh", newest, f"pinned: {pin_reason}"))
            continue
        out.append(
            Verdict(
                entry.resource_ref,
                "stale",
                newest,
                f"{entry.logical_id}: range {entry.version_range!r} floors at "
                f"{floor or 'no version'}, but {entry.resource_ref} ships {newest}. A "
                "range is frozen into `resolved_resources` when this PACKAGE is published "
                "and the import never re-resolves, so this release installs a superseded "
                "resource permanently — and re-publishing the resource cannot fix it, "
                "because the seeder never rewrites an existing release. Raise the floor "
                "and cut a new package release, or declare `pin_reason` in release.yaml.",
            )
        )
    return out


def _package_cases() -> list[tuple[str, str, list[Entry], dict[str, Any]]]:
    """``(label, package_id, entries, release)`` for the newest release of each package.

    Unmaintained packages are skipped (module docstring).
    """
    unmaintained = unmaintained_package_ids()
    out = []
    for artifact in sorted(_PACKAGES.iterdir()):
        if not artifact.is_dir() or artifact.name in unmaintained:
            continue
        versions = _versions(artifact)
        if not versions:
            continue
        version = artifact / versions[-1]
        manifest_path = version / "manifest.yaml"
        if not manifest_path.is_file():
            continue
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        release_path = version / "release.yaml"
        release = (
            yaml.safe_load(release_path.read_text(encoding="utf-8")) or {}
            if release_path.is_file()
            else {}
        )
        out.append((f"{artifact.name}/{versions[-1]}", artifact.name, _entries(manifest), release))
    return out


_CASES = _package_cases()


def test_there_are_packages_to_check() -> None:
    assert _CASES, "no shipped packages were found — the walk is wrong"


def test_unmaintained_packages_are_not_checked() -> None:
    checked = {package_id for _, package_id, _, _ in _CASES}
    assert not checked & unmaintained_package_ids(), sorted(checked & unmaintained_package_ids())


def test_the_resource_index_is_populated() -> None:
    """If the kind/plural mapping breaks every entry reports 'no versions shipped', which
    fails loudly — but name the cause anyway."""
    assert ("pipeline", "episodic-scene-extraction-pipeline") in _RESOURCE_VERSIONS
    assert ("prompt", "shot-window-enrichment-prompt") in _RESOURCE_VERSIONS
    assert ("schema", "scene-entity-type") in _RESOURCE_VERSIONS


@pytest.mark.parametrize(
    ("label", "package_id", "entries", "release"),
    _CASES,
    ids=[case[0] for case in _CASES],
)
def test_no_new_package_entry_trails_its_resource(
    label: str, package_id: str, entries: list[Entry], release: dict[str, Any]
) -> None:
    excused = _KNOWN_STALE.get(package_id, {})
    verdicts = check_package_floors(entries, release)

    unexpected = [
        v
        for v in verdicts
        if v.state in {"stale", "broken"} and excused.get(v.resource_ref) != v.newest
    ]
    assert not unexpected, f"[{label}]\n  " + "\n  ".join(v.detail for v in unexpected)

    # The ledger may shrink but never rot: an entry recorded as stale that is now fresh
    # must be removed, or the list stops describing the tree.
    fresh = {v.resource_ref for v in verdicts if v.state == "fresh"}
    now_fixed = sorted(fresh & set(excused))
    assert not now_fixed, (
        f"[{label}] {now_fixed} are recorded in _KNOWN_STALE but now floor on the newest "
        "shipped version. Remove them from the ledger."
    )


def test_the_ledger_describes_exactly_what_is_stale_today() -> None:
    """The count is the finding, and it is asserted so it cannot drift unnoticed."""
    actual: dict[str, dict[str, str]] = {}
    for _, package_id, entries, release in _CASES:
        stale = {
            v.resource_ref: v.newest
            for v in check_package_floors(entries, release)
            if v.state == "stale"
        }
        if stale:
            actual[package_id] = stale
    assert actual == _KNOWN_STALE, (
        "the known-stale ledger no longer matches the tree.\n"
        f"  in the tree but not the ledger: "
        f"{ {k: v for k, v in actual.items() if _KNOWN_STALE.get(k) != v} }\n"
        f"  in the ledger but not the tree: "
        f"{ {k: v for k, v in _KNOWN_STALE.items() if actual.get(k) != v} }"
    )


def test_the_debt_is_counted() -> None:
    # Paid off: no maintained package installs a superseded resource. A new finding is fixed
    # by a package release, not recorded here.
    assert _KNOWN_STALE == {}


class TestItReproducesTheTrap:
    """The superseded episodic package releases are the fixture.

    Each was published pointing at a pipeline version a later release fixed, and each
    looks clean if you only ask what its range resolves to TODAY — which is exactly why
    the floor is what gets checked.
    """

    #: The pipeline version the tree ships NOW, derived rather than written down.
    #
    # It was written down as "1.0.4" and broke the moment 1.0.5 was cut — five rows red
    # for a reason that had nothing to do with what any of them assert. A reproduction
    # fixture should fail when the BEHAVIOUR changes, not when an unrelated version is
    # added, so the only literals left here are the floors, which are frozen into
    # immutable published manifests and genuinely cannot move.
    #: Derived from the FIXTURE lineage, not the live catalog. The episodic pipeline was
    #: consolidated to a single 1.0.0 for main, so the live newest is now BEHIND the
    #: floors below and deriving from it would invert the very comparison this class
    #: reproduces. The fixture carries the lineage these floors were frozen against,
    #: which also makes the reproduction independent of the catalog, exactly as the
    #: note above wanted.
    _HISTORY = Path(__file__).resolve().parent / "fixtures" / "episodic-history"
    NEWEST_PIPELINE = sorted(
        (d.name for d in (_HISTORY / "pipeline").iterdir() if d.is_dir()),
        key=lambda n: [int(x) for x in n.split(".")],
    )[-1]
    #: The live catalog, with the episodic pipeline replaced by the fixture lineage.
    HISTORY_VERSIONS = {
        **_RESOURCE_VERSIONS,
        ("pipeline", "episodic-scene-extraction-pipeline"): sorted(
            (d.name for d in (_HISTORY / "pipeline").iterdir() if d.is_dir()),
            key=lambda n: [int(x) for x in n.split(".")],
        ),
    }

    def _entries(self, version: str) -> list[Entry]:
        manifest = yaml.safe_load(
            (self._HISTORY / "suite" / version / "manifest.yaml").read_text(encoding="utf-8")
        )
        return _entries(manifest)

    @pytest.mark.parametrize(
        ("version", "floor"), [("1.0.0", "1.0.1"), ("1.0.1", "1.0.1"), ("1.0.2", "1.0.3")]
    )
    def test_a_release_whose_floor_was_left_behind_is_flagged(
        self, version: str, floor: str
    ) -> None:
        stale = [
            v
            for v in check_package_floors(self._entries(version), {}, self.HISTORY_VERSIONS)
            if v.state == "stale"
        ]
        # The PIPELINE row is the fixture; the count is not asserted, for the same reason
        # NEWEST_PIPELINE is derived rather than written down. These releases pin every
        # resource they carry, so cutting a new version of ANY of them leaves one more
        # floor behind in each — `shot-window-enrichment-prompt` 1.1.0 made it two, and a
        # row turning red there would say nothing about whether the floor check works.
        # What this asserts is the behaviour: the check finds the left-behind floor and
        # names both ends of the gap.
        assert len(stale) >= 1
        pipeline = [v for v in stale if v.resource_ref == "episodic-scene-extraction-pipeline"]
        assert len(pipeline) == 1, [v.resource_ref for v in stale]
        assert f"floors at {floor}" in pipeline[0].detail
        assert f"ships {self.NEWEST_PIPELINE}" in pipeline[0].detail

    def test_resolution_alone_would_have_seen_nothing(self) -> None:
        """The counterfactual, pinned: `^1.0.1` resolves to the NEWEST body today, so a
        resolution-based check would pass every broken release in this fixture."""
        available = self.HISTORY_VERSIONS[("pipeline", "episodic-scene-extraction-pipeline")]
        assert resolve_range("^1.0.1", available) == available[-1] == self.NEWEST_PIPELINE

    def test_the_current_release_is_clean(self) -> None:
        """The newest package release in the LIVE catalog, found the same way the gate
        finds it, against the live version map.

        This row is the only one in the class that is about today rather than the
        fixture, and the distinction is load-bearing. It named "1.0.3" while 1.0.3 was
        current, which quietly inverted it the day 1.0.4 superseded it: it then asserted
        that a SUPERSEDED release is clean. Deriving it keeps the row asserting the thing
        it is named after — and it must read the live manifest, not the fixture of the
        same version name, or it asserts that a known-broken body is clean.
        """
        newest = _versions(_PACKAGES / "episodic-scene-extraction-suite")[-1]
        manifest = yaml.safe_load(
            (_PACKAGES / "episodic-scene-extraction-suite" / newest / "manifest.yaml").read_text(
                encoding="utf-8"
            )
        )
        verdicts = check_package_floors(_entries(manifest), {})
        assert [v for v in verdicts if v.state != "fresh"] == [], newest

    def test_a_declared_pin_is_respected(self) -> None:
        """Same as G14: a deliberate pin is allowed and has to say why."""
        entries = self._entries("1.0.2")
        assert [
            v
            for v in check_package_floors(entries, {}, self.HISTORY_VERSIONS)
            if v.state == "stale"
        ]
        assert not [
            v
            for v in check_package_floors(
                entries, {"pin_reason": "held for a demo"}, self.HISTORY_VERSIONS
            )
            if v.state == "stale"
        ]

    def test_an_unresolvable_range_is_flagged(self) -> None:
        entries = [Entry("x", "pipeline", "episodic-scene-extraction-pipeline", "^9.0.0")]
        broken = [v for v in check_package_floors(entries, {}) if v.state == "broken"]
        assert len(broken) == 1
        assert "resolves to nothing" in broken[0].detail

    def test_an_entry_naming_an_unshipped_resource_is_flagged(self) -> None:
        entries = [Entry("x", "pipeline", "no-such-pipeline", "^1.0.0")]
        broken = [v for v in check_package_floors(entries, {}) if v.state == "broken"]
        assert len(broken) == 1
        assert "are shipped" in broken[0].detail
