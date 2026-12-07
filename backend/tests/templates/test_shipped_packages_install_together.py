"""The shipped packages can be installed together into one tenant.

Fifteen standalone resources are shared by three to nine of the latest maintained package
releases (``interview-entity-type`` alone is in six news packages, ``analysis-audio-pipeline``
in nine). Before shared installations,
installing a second such package collided on every one of them. This gate runs the real
resolver over the real library: for every ordered pair of latest package releases,
installing the first and then the second must be executable — every shared resource is
adopted or upgraded within every consumer's range, never blocked.

A new resource major that strands an existing package turns this red at merge-request
time, which is the point: the author finds out, not a tenant.

Packages listed in ``extensions/templates/unmaintained.yaml`` are left out. No deployment's
catalog offers them, so no tenant installs one beside anything, and they get no new
release, so counting them would hold every resource they share with a maintained package
(the news entity and relationship types, ``analysis-audio-pipeline``) at its current major
for good.

"""

from __future__ import annotations

import itertools
from functools import cache
from pathlib import Path

import pytest
import yaml
from domain.resolution import (
    Action,
    Consumer,
    InstalledResource,
    Intent,
    RequestedResource,
    ResolutionInput,
    resolve,
)
from domain.semver import Version, resolve_range
from domain.sharing import installation_key

from tests.shipped_templates import (
    shipped_package_manifests,
    shipped_resource_manifests,
    unmaintained_package_ids,
)


@cache
def _published() -> dict[str, tuple[str, ...]]:
    """``resource_ref -> shipped versions`` from the resource library."""
    out: dict[str, list[str]] = {}
    for manifest in shipped_resource_manifests():
        ref, version = manifest.parent.parent.name, manifest.parent.name
        out.setdefault(ref, []).append(version)
    return {ref: tuple(versions) for ref, versions in out.items()}


@cache
def _latest_packages() -> dict[str, Path]:
    """``package_id -> manifest`` of its highest shipped release, unmaintained packages left out."""
    unmaintained = unmaintained_package_ids()
    latest: dict[str, tuple[Version, Path]] = {}
    for manifest in shipped_package_manifests():
        pkg, version = manifest.parent.parent.name, Version.parse(manifest.parent.name)
        if pkg in unmaintained:
            continue
        if pkg not in latest or version > latest[pkg][0]:
            latest[pkg] = (version, manifest)
    return {pkg: path for pkg, (_, path) in sorted(latest.items())}


def _requested(manifest: Path) -> list[RequestedResource]:
    spec = yaml.safe_load(manifest.read_text()).get("spec") or {}
    return [
        RequestedResource(
            logical_id=r["logical_id"],
            kind=r["kind"],
            resource_ref=r["resource_ref"],
            declared_range=r["version_range"],
            # What the publisher pins: the highest shipped version inside the range.
            pinned_version=resolve_range(r["version_range"], _published()[r["resource_ref"]]),
            private=(r.get("instance") == "private"),
        )
        for r in spec.get("resources") or []
    ]


def _install(installed: dict[str, InstalledResource], package: str) -> list[str]:
    """Resolve and apply one install. Returns the blockers' messages (empty = installed)."""
    me = installation_key("package", package)
    resolution = resolve(
        ResolutionInput(
            installation=me,
            intent=Intent.INSTALL,
            requested=_requested(_latest_packages()[package]),
            installed=installed,
            published=_published(),
        )
    )
    if not resolution.executable:
        return [f"{r.resource_ref}: {r.blocker.message}" for r in resolution.blocked]
    for row in resolution.resources:
        assert row.action in {Action.CREATE, Action.ADOPT, Action.UPGRADE}
        consumers = tuple(
            Consumer(i.installation, i.logical_id, i.declared_range, i.pinned_version)
            for i in row.impacts
        )
        installed[row.resource_key] = InstalledResource(
            kind=row.kind,
            resource_ref=row.resource_ref,
            version=row.to_version,
            consumers=consumers,
            instance=me if row.resource_key.endswith(f"#{me}") else None,
        )
    return []


def test_the_library_has_shared_resources_to_check() -> None:
    # Guard against the gate silently checking nothing if the overlap ever disappears.
    users: dict[str, int] = {}
    for manifest in _latest_packages().values():
        for r in _requested(manifest):
            users[r.resource_ref] = users.get(r.resource_ref, 0) + 1
    assert sum(1 for n in users.values() if n > 1) >= 1


def test_only_the_unmaintained_packages_are_left_out() -> None:
    shipped = {manifest.parent.parent.name for manifest in shipped_package_manifests()}
    assert set(_latest_packages()) == shipped - unmaintained_package_ids()


@pytest.mark.parametrize(
    ("first", "second"),
    list(itertools.permutations(sorted(_latest_packages()), 2)),
    ids=lambda p: p,
)
def test_any_two_latest_packages_install_together(first: str, second: str) -> None:
    installed: dict[str, InstalledResource] = {}
    assert _install(installed, first) == []
    assert _install(installed, second) == [], f"installing {second} after {first} is blocked"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("content-routing-suite", "news-persona-package"),
        ("news-persona-package", "content-routing-suite"),
    ],
    ids=lambda p: p,
)
def test_news_persona_package_shares_the_content_routing_schema(first: str, second: str) -> None:
    """News Persona Package carries Content Routing (5.0.0: the schema, both prompts and
    the pipeline) so its routed consumer's ``{{ref:schema.content.routing}}`` resolves at
    import and routing always runs. Whichever package comes second ADOPTS what the first
    created, so the tenant has one routing pipeline writing one block id, the one the
    routed consumer waits for."""
    installed: dict[str, InstalledResource] = {}
    assert _install(installed, first) == []
    assert _install(installed, second) == []
    both = {installation_key("package", first), installation_key("package", second)}
    for ref in ("content-routing-schema", "content-routing-pipeline"):
        records = [r for r in installed.values() if r.resource_ref == ref]
        assert len(records) == 1, (ref, records)
        assert {c.installation for c in records[0].consumers} == both, ref


def test_every_latest_package_installs_into_one_tenant() -> None:
    installed: dict[str, InstalledResource] = {}
    for package in _latest_packages():
        assert _install(installed, package) == [], f"{package} is blocked"
    # One copy per shared resource, however many packages use it.
    refs = [r.resource_ref for r in installed.values() if r.instance is None]
    assert len(refs) == len(set(refs))
    # ...and the sharing actually happened: some resource has several consumers.
    shared = {r.resource_ref: len(r.consumers) for r in installed.values() if len(r.consumers) > 1}
    # Five maintained news packages since the third main merge: the async external- and
    # native-diarization suites, news-interview-extraction-suite, news-persona-package (the
    # lower-third package) and live-source-interviews. Main retired the two lower-third
    # suites (unmaintained since 2026-11-16) and the first-generation suites stay out.
    assert shared.get("interview-entity-type") == 5, shared


def test_live_source_interviews_installs_beside_the_packages_it_is_used_with() -> None:
    """The live package next to the VoD news package and the two live packages it needs.

    In either order relative to news-persona-package, the graph's shared resources must be
    adopted (one copy), never blocked (live-hour-interview-analysis acceptance criterion 11).
    """
    companions = ["news-persona-package", "live-source-analysis", "live-source-essentials"]
    for order in (
        [*companions, "live-source-interviews"],
        ["live-source-interviews", *companions],
    ):
        installed: dict[str, InstalledResource] = {}
        for package in order:
            assert _install(installed, package) == [], f"{package} is blocked in {order}"
        refs = [r.resource_ref for r in installed.values() if r.instance is None]
        assert len(refs) == len(set(refs)), order
        consumers = {r.resource_ref: len(r.consumers) for r in installed.values()}
        assert consumers["interview-entity-view"] == 2, consumers
        assert consumers["interview-entity-type"] == 2, consumers
        # The frame reads use the live-only prompt (no prompt caching); the shared
        # lower-third prompt stays news-persona-package's alone (design FU3).
        assert consumers["lower-third-extraction-live-prompt"] == 1, consumers
        assert consumers["lower-third-extraction-prompt"] == 1, consumers
