"""Shipped templates their owner no longer uses stay in the repository, unpublished.

``extensions/templates/unmaintained.yaml`` names them: packages, plus the resources
only those packages carry. The catalog seeder skips every version of each entry at
synth (``infra/constructs/domain/platform_template_seeder.py``), so no deployment
offers them, and hydration refuses to select one (``infra/hydration.py``). An
installation made before keeps working; nothing is deleted.

What can go wrong, and fails here instead:

* the registry outlives the code, or names a replacement package that is gone;
* a resource only unmaintained packages carry is left off ``resources`` — it would
  still publish, as an orphan nobody can import through its package;
* a resource some other package still carries (in ANY version) is put on
  ``resources`` — that package could no longer publish, and the deploy would fail;
* another template starts depending on an entry, by declared dependency or by
  naming it in its body;
* an entry becomes hydratable, or a README stops saying it is unmaintained.

To revive an entry, remove it from the registry and its READMEs' notice on purpose.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from tests.shipped_templates import (
    packages_root,
    resources_root,
    shipped_package_manifests,
    shipped_resource_manifests,
)

_REGISTRY = Path(__file__).resolve().parents[3] / "extensions" / "templates" / "unmaintained.yaml"

#: The phrase every unmaintained entry's README opens its notice with.
NOTICE = "No longer used or maintained"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _registry() -> dict:
    data = _load(_REGISTRY)
    assert set(data) <= {"packages", "resources"}, sorted(data)
    return {"packages": data.get("packages") or {}, "resources": data.get("resources") or {}}


def _versions(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "manifest.yaml").is_file())


def _package_resources(manifest: Path) -> set[str]:
    return {
        str(r.get("resource_ref"))
        for r in (_load(manifest).get("spec") or {}).get("resources") or []
    }


def _resource_dir(entry_id: str) -> Path:
    matches = sorted(p for p in resources_root().glob(f"*/{entry_id}") if p.is_dir())
    assert len(matches) == 1, f"{entry_id} is under {len(matches)} kind folders"
    return matches[0]


def _body_without_description(body: Path) -> str:
    """The body text a use would be in: a JSON body without its top-level ``description``.

    That field is prose about the pipeline, and a body may say what it derives from, for
    example the pipeline it was built on. Every node configuration, edge and trigger is
    still searched.
    """
    text = body.read_text(encoding="utf-8")
    if body.suffix != ".json":
        return text
    data = json.loads(text)
    if isinstance(data, dict):
        data.pop("description", None)
    return json.dumps(data)


REGISTRY = _registry()
PACKAGES: dict[str, dict] = REGISTRY["packages"]
RESOURCES: dict[str, str] = REGISTRY["resources"]


def test_every_registry_entry_is_documented() -> None:
    """The registry may be empty (the reset deleted every unmaintained entry outright);
    an entry added later still has to say when, why and what to import instead."""
    for package_id, entry in PACKAGES.items():
        assert entry.get("since") and entry.get("reason"), package_id
        assert entry.get("use_instead"), f"{package_id} must say what to import instead"


def test_every_unmaintained_package_is_still_shipped() -> None:
    """Held back from publication, not deleted; editing this file is how one is withdrawn.

    The registry may be empty, so these four tests loop instead of parametrizing: an empty
    parameter set made pytest skip them.
    """
    for package_id in sorted(PACKAGES):
        assert _versions(packages_root() / package_id), (
            f"{package_id} is gone; drop it from the registry"
        )


def test_every_unmaintained_resource_is_still_shipped_under_its_kind() -> None:
    for resource_id in sorted(RESOURCES):
        directory = _resource_dir(resource_id)
        assert directory.parent.name == f"{RESOURCES[resource_id]}s", (resource_id, directory)
        assert _versions(directory)


def test_resources_are_exactly_those_only_unmaintained_packages_carry() -> None:
    """Every version of every package counts: an old release of a maintained package
    still publishes, and it cannot without the resources it names."""
    carriers: dict[str, set[str]] = {}
    for manifest in shipped_package_manifests():
        for ref in _package_resources(manifest):
            carriers.setdefault(ref, set()).add(manifest.parent.parent.name)
    candidates = {ref for ref, pkgs in carriers.items() if pkgs & set(PACKAGES)}
    unique = {ref for ref in candidates if carriers[ref] <= set(PACKAGES)}
    assert set(RESOURCES) == unique, (
        f"missing (would publish as orphans): {sorted(unique - set(RESOURCES))}; "
        f"still carried by a maintained package: {sorted(set(RESOURCES) - unique)}"
    )


def test_no_other_template_depends_on_or_names_an_unmaintained_resource() -> None:
    """A declared dependency or a literal in another body (a trigger's source pipeline,
    a child-pipeline call, a prompt bound by slug) would be a use. Prose is fine."""
    offenders: list[str] = []
    for manifest in shipped_resource_manifests():
        owner, version = manifest.parent.parent.name, manifest.parent.name
        if owner in RESOURCES:
            continue
        spec = _load(manifest).get("spec") or {}
        for dep in spec.get("dependencies") or []:
            if dep.get("target") in RESOURCES:
                offenders.append(f"{owner}@{version} declares {dep.get('type')} -> {dep['target']}")
        body = manifest.parent / str((spec.get("body") or {}).get("path") or "body.json")
        if body.is_file():
            text = _body_without_description(body)
            offenders.extend(
                f"{owner}@{version} body names {rid}" for rid in RESOURCES if rid in text
            )
    assert not offenders, "unmaintained templates still in use: " + "; ".join(offenders)


def test_nothing_unmaintained_hydrates() -> None:
    """Hydration installs into every tenant, which is use by definition (and the catalog
    would not hold the entry to install)."""
    roots = [packages_root() / p for p in PACKAGES] + [_resource_dir(r) for r in RESOURCES]
    hydrated = [
        f"{root.name}@{version}"
        for root in roots
        for version in _versions(root)
        if ((_load(root / version / "manifest.yaml").get("spec") or {}).get("hydration") or {})
    ]
    assert not hydrated, f"unmaintained templates declare hydration: {hydrated}"


def test_the_readme_says_so() -> None:
    for entry in sorted([*PACKAGES, *RESOURCES]):
        root = packages_root() / entry if entry in PACKAGES else _resource_dir(entry)
        readme = root / "README.md"
        assert readme.is_file(), f"{entry} has no README to carry the notice"
        assert NOTICE in readme.read_text(encoding="utf-8"), f"{readme} lost its notice"


def test_the_replacements_are_shipped_and_maintained() -> None:
    for package_id in sorted(PACKAGES):
        for replacement in PACKAGES[package_id]["use_instead"]:
            assert replacement not in PACKAGES, f"{replacement} is itself unmaintained"
            assert _versions(packages_root() / replacement), f"{replacement} is not shipped"
