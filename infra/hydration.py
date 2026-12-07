"""Derive what a deployment hydrates from the manifests — the pin tuples that used to be constants.

``TemplatesService.HYDRATED_PIPELINE_TEMPLATES`` and its three siblings were
hand-maintained ``(id, version)`` tuples in ``infra/constants``. Each had to agree
with a manifest marker (``spec.hydration.auto``) and synth checked that it did —
but nothing made a *new* version replace the pin, so shipping 1.9.0 with the
marker could silently leave 1.8.0 hydrated.

Now the manifest says both things (R6):

- ``hydration.auto: true``      — this version is *fit* to hydrate unattended
- ``hydration.platform: true``  — this artifact is *selected*; every deployment
                                   hydrates its highest ``platform: true`` version

and this module derives the four sets::

    pipelines      = highest platform version of every pipeline resource
    prompts        = highest platform version of every prompt resource
    starter_packs  = highest platform version of every package
    entity_views   = highest platform version of every entity-view resource

Pure Python + yaml, no CDK, so ``constants`` can import it at module load and
tests can call it against a fixture tree.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# `yaml` is imported inside derive_hydrated_set, not here. `constants` imports this module
# at load, and `constants` must stay importable by a bare interpreter: the model-artifact
# buildspecs read the registry with `python -c "from constants import ..."` before any
# dependency is installed. A module-level import made every one of those fail with
# ModuleNotFoundError: No module named 'yaml'.

__all__ = ["HydratedSet", "derive_hydrated_set", "repo_root_from_here"]


def repo_root_from_here() -> Path:
    return Path(__file__).resolve().parents[1]


_BARE_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def _semver_key(version: str) -> tuple[int, int, int]:
    major, minor, patch = version.split("-")[0].split(".")[:3]
    return int(major), int(minor), int(patch)


@dataclass(frozen=True)
class HydratedSet:
    pipelines: tuple[tuple[str, str], ...] = ()
    prompts: tuple[tuple[str, str], ...] = ()
    starter_packs: tuple[tuple[str, str], ...] = ()
    entity_views: tuple[tuple[str, str], ...] = ()
    #: Anything else marked ``platform: true`` (a kind no hydration path consumes).
    unrouted: tuple[tuple[str, str, str], ...] = field(default=())  # (kind, id, version)


class HydrationDerivationError(ValueError):
    pass


def _unmaintained_entry_ids(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """``(packages, resources)`` named by ``extensions/templates/unmaintained.yaml``.

    Read here rather than through ``template_sources.unmaintained_templates`` on
    purpose: this module must stay loadable by path with nothing else on
    ``sys.path`` (lint gate G6 does exactly that), and ``template_sources`` is a
    sibling it cannot import then. The two readers accept the same shape; the
    template domain's guard test validates the file itself.
    """
    import yaml  # type: ignore[import-untyped]  # deferred: see the note at the imports

    path = root / "extensions" / "templates" / "unmaintained.yaml"
    if not path.is_file():
        return frozenset(), frozenset()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    packages = data.get("packages") or {}
    resources = data.get("resources") or {}
    return frozenset(map(str, packages)), frozenset(map(str, resources))


def derive_hydrated_set(repo_root: Path | None = None) -> HydratedSet:
    import yaml  # type: ignore[import-untyped]  # deferred: see the note at the imports

    root = repo_root or repo_root_from_here()
    templates = root / "extensions" / "templates"
    # Never published, so never hydratable: hydrating one would import an entry the
    # catalog does not hold, and select something its owner retired.
    unmaintained_packages, unmaintained_resources = _unmaintained_entry_ids(root)
    # (kind, id) → {version: manifest_dir}
    selected: dict[tuple[str, str], dict[str, Path]] = {}

    for manifest in sorted(templates.glob("**/manifest.yaml")):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        spec = data.get("spec") or {}
        hyd = spec.get("hydration") or {}
        if not hyd.get("platform"):
            continue
        if not hyd.get("auto"):
            raise HydrationDerivationError(
                f"{manifest}: hydration.platform: true without hydration.auto: true "
                "(a selected version must be fit to hydrate)"
            )
        kind = data.get("kind")
        meta = data.get("metadata") or {}
        if kind == "TemplatePackage":
            key = ("package", meta["package_id"])
            version = manifest.parent.name
        elif kind == "StandaloneResource":
            key = (meta["kind"], meta["standalone_resource_id"])
            version = spec.get("declared_version") or manifest.parent.name
        else:
            raise HydrationDerivationError(f"{manifest}: unknown kind {kind!r}")
        if key[1] in (unmaintained_packages if key[0] == "package" else unmaintained_resources):
            raise HydrationDerivationError(
                f"{manifest}: {key[1]} is listed in extensions/templates/unmaintained.yaml, "
                "so it is never published and cannot be hydrated; drop hydration.platform "
                "or revive the entry"
            )
        selected.setdefault(key, {})[version] = manifest.parent

    pipelines: list[tuple[str, str]] = []
    prompts: list[tuple[str, str]] = []
    packs: list[tuple[str, str]] = []
    views: list[tuple[str, str]] = []
    unrouted: list[tuple[str, str, str]] = []
    for (kind, entry_id), versions in sorted(selected.items()):
        version = max(versions, key=_semver_key)
        if kind == "pipeline":
            pipelines.append((entry_id, version))
        elif kind == "prompt":
            prompts.append((entry_id, version))
        elif kind == "package":
            packs.append((entry_id, version))
        elif kind == "entity-view":
            views.append((entry_id, version))
        else:
            unrouted.append((kind, entry_id, version))

    return HydratedSet(
        pipelines=tuple(pipelines),
        prompts=tuple(prompts),
        starter_packs=tuple(packs),
        entity_views=tuple(views),
        unrouted=tuple(unrouted),
    )


@lru_cache(maxsize=1)
def cached_hydrated_set() -> HydratedSet:
    """The repo's own hydrated set, computed once per process (for ``constants``)."""
    return derive_hydrated_set()


# ---------------------------------------------------------------------------
# Agents — the shipped version of each agent is the highest version directory
# ---------------------------------------------------------------------------


def agent_versions(agent_id: str, repo_root: Path | None = None) -> tuple[str, ...]:
    """Bare-semver version directories under ``extensions/agents/<agent_id>/``, ascending."""
    root = repo_root or repo_root_from_here()
    agent_dir = root / "extensions" / "agents" / agent_id
    # Only bare x.y.z directories are versions (G5). A stray `1.2.0-wip/` or
    # `1.1.1.bak/` next to them must not become the version a deployment ships.
    versions = (
        [p.name for p in agent_dir.iterdir() if p.is_dir() and _BARE_SEMVER.match(p.name)]
        if agent_dir.is_dir()
        else []
    )
    return tuple(sorted(versions, key=_semver_key))


def latest_agent_version(agent_id: str, repo_root: Path | None = None) -> str:
    """The version a deployment ships for ``agent_id`` — replaces the hardcoded path/tag."""
    versions = agent_versions(agent_id, repo_root)
    if not versions:
        raise HydrationDerivationError(
            f"no version directories under extensions/agents/{agent_id}/"
        )
    return versions[-1]


def agent_source_relpath(agent_id: str, repo_root: Path | None = None) -> str:
    return f"extensions/agents/{agent_id}/{latest_agent_version(agent_id, repo_root)}"
