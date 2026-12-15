"""G21 — model packages validate against ``ModelPackage`` and the trusted driver registry.

G1 parses every ``extensions/models/<id>/<ver>/manifest.yaml`` for shape. This gate runs
the second pass against the real
``extensions/model-runtime-drivers/registry.yaml``: every driver reference names a
registered driver whose state allows a reference (a ``future`` driver never passes), a
registered version satisfies its range, its ``config`` passes that driver's own JSON
schema, the driver declares the image contract and architectures, and ``images[]``
holds a source for each. It also checks what only the repository can answer: an
``images[].ref`` names an image version directory that exists and builds for that
architecture, and that the image is reproducible: every upstream
``FROM`` pins a digest, no ``apt-get upgrade`` runs, and every ``pip install`` in the
Dockerfile or its install scripts uses ``--require-hashes``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from . import common
from .common import GateResult, load_json, load_yaml
from .gates_release import Context

_LINT = common.REPO_ROOT / "scripts" / "model_runtime"
if str(_LINT) not in sys.path:
    sys.path.insert(0, str(_LINT))
from image_lint import reproducibility_problems as _reproducibility_problems  # noqa: E402


def reproducibility_problems(version_dir: Path) -> list[str]:
    """findings for an image version (``scripts/model_runtime/image_lint.py``)."""
    return _reproducibility_problems(version_dir, repo_root=common.REPO_ROOT)


_PLATFORM = {"amd64": "linux/amd64", "arm64": "linux/arm64"}


def _image_platforms(manifest: dict[str, Any]) -> set[str]:
    build = manifest.get("build") or {}
    platforms = {build.get("platform") or "linux/arm64"}
    platforms.update(
        v.get("platform") for v in build.get("variants") or [] if v.get("platform")
    )
    return platforms


def _check_image_refs(result: GateResult, manifest_path: Path, package: Any) -> None:
    for i, image in enumerate(package.spec.images):
        if image.ref is None:
            continue
        image_manifest = common.REPO_ROOT / image.ref / "image-manifest.json"
        if not image_manifest.is_file():
            result.add(
                manifest_path,
                f"spec.images.{i}.ref: {image.ref} has no image-manifest.json",
            )
            continue
        try:
            platforms = _image_platforms(load_json(image_manifest))
        except Exception as exc:  # noqa: BLE001 — G1 reports the image manifest itself
            result.add(
                manifest_path, f"spec.images.{i}.ref: {image.ref} is unreadable: {exc}"
            )
            continue
        for problem in reproducibility_problems(image_manifest.parent):
            result.add(
                manifest_path,
                f"spec.images.{i}: {image.ref} is not reproducible (R4.5): {problem}",
            )
        if _PLATFORM[image.architecture] not in platforms:
            result.add(
                manifest_path,
                f"spec.images.{i}: {image.ref} builds {sorted(platforms)}, not "
                f"{_PLATFORM[image.architecture]} ({image.architecture})",
            )


def gate_g21_model_packages(
    ctx: Context, *, registry_path: Path | None = None
) -> GateResult:
    result = GateResult(
        "G21",
        "model packages validate against ModelPackage and the trusted driver registry",
    )
    rt = common.runtime_models()
    registry_path = registry_path or common.DRIVER_REGISTRY
    try:
        registry = rt["load_registry"](registry_path)
    except Exception as exc:  # noqa: BLE001 — a broken registry is the finding
        result.add(registry_path, f"driver registry does not load: {exc}")
        return result

    for version in ctx.versions:
        if version.family != "model" or not version.manifest.is_file():
            continue
        result.checked += 1
        try:
            data = load_yaml(version.manifest)
        except Exception:  # noqa: BLE001 — G1 reports unreadable files
            continue
        try:
            validated = rt["load_model_package"](data, registry)
        except rt["ManifestError"] as exc:
            for issue in exc.issues:
                result.add(version.manifest, str(issue))
            continue
        except rt["RuntimeModelError"] as exc:
            result.add(version.manifest, str(exc))
            continue
        meta = validated.package.metadata
        # Generated Hub packages own the hf- prefix and commit versions; a shipped
        # package using either could be confused with, or shadow, a Hub installation.
        if meta.model_id.startswith("hf-"):
            result.add(
                version.manifest,
                f"model_id {meta.model_id}: hf- is reserved for Hub imports",
            )
        if not re.fullmatch(r"\d+\.\d+\.\d+", meta.version):
            result.add(
                version.manifest, f"version {meta.version}: a shipped package is x.y.z"
            )
        _check_image_refs(result, version.manifest, validated.package)

    _check_test_fixtures(result)
    result.note = "drivers: " + ", ".join(
        f"{e.label} [{e.acceptance}]" for e in registry.entries
    )
    return result


#: Test-only packages: their model_id starts with this and nothing may list them.
TEST_FIXTURE_PREFIX = "test-"
#: Where a package could be listed: every extension and the seeded platform template catalog.
_LISTING_ROOTS = ("extensions", "infra/custom_resources/seed_platform_templates/catalog")


def _check_test_fixtures(result: GateResult) -> None:
    """A test-only package is referenced nowhere but its own directory.

    A catalog, template or other package naming it would make a fixture installable or
    selectable in a real deployment.
    """
    models = common.REPO_ROOT / "extensions" / "models"
    fixtures = sorted(
        d.name for d in models.iterdir() if d.is_dir() and d.name.startswith(TEST_FIXTURE_PREFIX)
    )
    if not fixtures:
        return
    for root_name in _LISTING_ROOTS:
        root = common.REPO_ROOT / root_name
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix not in (".yaml", ".yml", ".json") or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for fixture in fixtures:
                own = models / fixture
                if own in path.parents:
                    continue
                if fixture in text:
                    result.add(
                        path,
                        f"lists the test-only package {fixture}; fixtures are never in a catalog",
                    )


def gate_g22_huggingface_catalog(
    ctx: Context, *, catalog_path: Path | None = None
) -> GateResult:
    """The Hugging Face catalog validates, and its generated JSON is current."""
    result = GateResult(
        "G22", "the Hugging Face catalog validates and its generated copy is current"
    )
    hf = common.runtime_models()["hf_catalog"]
    path = catalog_path or common.REPO_ROOT / hf.CATALOG_RELATIVE_PATH
    if not path.is_file():
        result.add(path, "missing")
        return result
    try:
        catalog = hf.load_catalog(path)
    except Exception as exc:  # noqa: BLE001 — every schema failure is a finding
        result.add(path, f"invalid: {exc}")
        return result
    snapshots = common.REPO_ROOT / "extensions" / "models" / "hub-snapshots"
    ts = common.runtime_models()["test_sets"]
    sets_root = common.REPO_ROOT / ts.TEST_SETS_RELATIVE_PATH
    for entry in catalog.import_:
        for problem in import_entry_problems(entry, snapshots):
            result.add(path, f"import {entry.repo}#{entry.variant}: {problem}")
        if entry.trust_evidence is not None:
            for problem in ts.evidence_problems(
                entry.trust_evidence,
                task=entry.task,
                root=sets_root,
                revision=entry.revision,
                profile=entry.profile,
            ):
                result.add(
                    path,
                    f"import {entry.repo}#{entry.variant} trust_evidence: {problem}",
                )
    for remote in catalog.remote:
        if remote.trust_evidence is not None:
            for problem in ts.evidence_problems(
                remote.trust_evidence, task=remote.task, root=sets_root, remote=True
            ):
                result.add(
                    path,
                    f"remote {remote.repo} ({remote.task}) trust_evidence: {problem}",
                )
    generated = common.REPO_ROOT / hf.GENERATED_RELATIVE_PATH
    expected = hf.render(catalog)
    if not generated.is_file() or generated.read_text(encoding="utf-8") != expected:
        result.add(
            generated,
            "stale: run python3 scripts/model_runtime/render_hf_catalog.py",
        )
    result.checked = 1
    return result


def hub_vetting() -> Any:
    """``scripts/model_runtime/hub_vetting.py``, the rules the staging build applies."""
    import importlib.util  # noqa: PLC0415

    name = "medialake_hub_vetting"
    if name in sys.modules:
        return sys.modules[name]
    # _LINT, not REPO_ROOT: tests point REPO_ROOT at a temporary tree that has no scripts.
    path = _LINT / "hub_vetting.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def import_entry_problems(entry: Any, snapshots: Path) -> list[str]:
    """Vet one catalog ``import:`` entry against its committed snapshot.

    The snapshot is the Hub API response at the entry's commit plus the content and SHA-256 of
    the small files the rules read. The entry's file list must be exactly what the profile
    selects, with the snapshot's sizes and hashes, and every rule must pass. A gated
    repository is vetted as if the deployment holds the import token: whether it does is a
    per-deployment fact the preflight checks, not a property of the catalog.

    An entry's ``companions`` are vetted the same way, each against its own snapshot and the
    companion rules for its mount; their weights count towards the base's fit.
    """
    hv = hub_vetting()
    companions = list(getattr(entry, "companions", None) or [])
    extra = sum(
        f.size for c in companions for f in c.files if f.file.endswith(hv.WEIGHT_SUFFIXES)
    )
    problems = _repo_problems(
        hv,
        snapshots,
        repo=entry.repo,
        revision=entry.revision,
        license_id=entry.license,
        license_override=entry.license_override,
        scan_review=entry.scan_review,
        files=entry.files,
        vet=lambda **kw: hv.vet_hub_model(
            profile=entry.profile,
            extra_weight_bytes=extra,
            only_files=[f.file for f in entry.files],
            **kw,
        ),
    )
    for c in companions:
        problems += [
            f"companion {c.repo}: {p}"
            for p in _repo_problems(
                hv,
                snapshots,
                repo=c.repo,
                revision=c.revision,
                license_id=c.license,
                license_override=c.license_override,
                scan_review=c.scan_review,
                files=c.files,
                vet=lambda c=c, **kw: hv.vet_companion(mount=c.mount, **kw),
            )
        ]
    return problems


def _repo_problems(
    hv: Any,
    snapshots: Path,
    *,
    repo: str,
    revision: str,
    license_id: str,
    license_override: Any,
    scan_review: Any,
    files: Any,
    vet: Any,
) -> list[str]:
    """One repository of an entry against its snapshot (see :func:`import_entry_problems`)."""
    snap_path = snapshots / f"{repo}@{revision}.json"
    if not snap_path.is_file():
        return [f"no snapshot hub-snapshots/{repo}@{revision}.json"]
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    recorded = snap.get("files") or {}
    contents = {k: v["content"].encode() for k, v in recorded.items() if "content" in v}
    override = None
    if license_override is not None:
        o = license_override
        override = hv.LicenseOverride(
            o.license_name, license_id, o.decision, o.reviewer, o.mr
        )
    review = None
    if scan_review is not None:
        r = scan_review
        review = hv.ScanReview(r.decision, r.reviewer, r.mr)
    vetting = vet(
        repo=repo,
        revision=revision,
        api=snap["api"],
        contents=contents,
        has_import_token=True,
        license_override=override,
        scan_review=review,
    )
    problems = [f"{r.rule} {r.code}: {r.message}" for r in vetting.refusals]
    if vetting.license and vetting.license != license_id:
        problems.append(f"license {license_id} but the Hub card maps to {vetting.license}")
    selected = {f.path: f for f in vetting.selected}
    listed = {f.file: f for f in files}
    for name in sorted(selected.keys() - listed.keys()):
        problems.append(f"the profile selects {name}, which the entry does not list")
    for name in sorted(listed.keys() - selected.keys()):
        problems.append(f"the entry lists {name}, which the profile does not select")
    for name in sorted(selected.keys() & listed.keys()):
        hub, mine = selected[name], listed[name]
        if hub.size != mine.size or hub.lfs != mine.lfs:
            problems.append(f"{name}: size/lfs differ from the snapshot")
        if hub.lfs and hub.sha256 != mine.sha256:
            problems.append(f"{name}: sha256 differs from lfs.sha256")
        if not hub.lfs:
            if hub.git_sha1 != mine.git_sha1:
                problems.append(f"{name}: git_sha1 differs from the snapshot blobId")
            known = (recorded.get(name) or {}).get("sha256")
            if known is None:
                problems.append(
                    f"{name}: the snapshot records no sha256 for this non-LFS file"
                )
            elif known != mine.sha256:
                problems.append(f"{name}: sha256 differs from the snapshot")
    return problems


def gate_g23_test_sets(ctx: Context, *, root: Path | None = None) -> GateResult:
    """Every test set validates, covers its task and pins its inputs (task 5.1a)."""
    del ctx
    result = GateResult(
        "G23", "model test sets validate, cover their task and pin their inputs"
    )
    ts = common.runtime_models()["test_sets"]
    base = root or common.REPO_ROOT / ts.TEST_SETS_RELATIVE_PATH
    if not base.is_dir():
        return result
    for folder in sorted(p for p in base.glob("*/*") if p.is_dir()):
        ref = f"{folder.parent.name}@{folder.name}"
        label = (
            ts.TEST_SETS_RELATIVE_PATH / folder.parent.name / folder.name
        ).as_posix()
        try:
            test_set, thresholds, _ = ts.load_test_set(base, ref)
        except Exception as exc:  # noqa: BLE001 — every schema failure is a finding
            result.add(label, f"invalid: {exc}")
            continue
        for problem in ts.input_problems(test_set, folder):
            result.add(label, problem)
        if (
            test_set.task in ts.SUBJECTIVE_TASKS
            and thresholds.subjective_review != "required"
        ):
            result.add(
                label,
                f"{test_set.task} output needs a reviewer: subjective_review must be required",
            )
        stray = (
            sorted(
                p.relative_to(folder).as_posix()
                for p in (folder / "inputs").rglob("*")
                if p.is_file()
                and p.relative_to(folder).as_posix()
                not in {i.input for i in test_set.items}
            )
            if (folder / "inputs").is_dir()
            else []
        )
        for name in stray:
            result.add(label, f"{name} is not an item input")
        result.checked += 1
    return result
