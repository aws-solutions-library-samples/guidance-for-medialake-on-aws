"""Gates G1–G3, G8, G11: structure, monotonic dates, plausible dates, anti-regression, generated docs.

Each gate is a function ``(ctx) -> GateResult``. Gates never raise on content
problems — they record findings — so one broken file cannot hide the rest.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from . import common
from .common import GateResult, load_json, load_yaml, rel
from .discovery import Artifact, Version, iter_artifacts


@dataclass
class Context:
    """Everything the gates share: discovered artifacts and parsed records."""

    extensions_root: Path
    artifacts: list[Artifact] = field(default_factory=list)
    #: version.dir → parsed ReleaseRecord (only for versions whose record parsed)
    records: dict[Path, Any] = field(default_factory=dict)
    today: date = field(default_factory=date.today)

    @classmethod
    def build(cls, extensions_root: Path) -> Context:
        ctx = cls(extensions_root=extensions_root)
        ctx.artifacts = list(iter_artifacts(extensions_root))
        return ctx

    @property
    def versions(self) -> list[Version]:
        return [v for a in self.artifacts for v in a.versions]


# ---------------------------------------------------------------------------
# G1 — structure: release.yaml present and valid; manifest parses strictly
# ---------------------------------------------------------------------------


def _parse_manifest(version: Version) -> tuple[bool, str]:
    """Parse the family's manifest strictly. Returns (ok, message)."""
    path = version.manifest
    if not path.is_file():
        return False, f"missing {path.name}"
    try:
        if version.family in ("resource", "package"):
            common.templates_models()["parse_source_manifest"](load_yaml(path))
        elif version.family == "node":
            common.nodes_models()["NodeVersionDefinition"].model_validate(load_json(path))
        elif version.family == "connector":
            # Typed connector model lands with task 2's follow-on; until then the
            # file must at least be a YAML mapping with name + version.
            data = load_yaml(path)
            if not isinstance(data, dict) or "version" not in data:
                return False, "template.yaml must be a mapping with a version"
        elif version.family == "agent":
            data = load_json(path)
            if not isinstance(data, dict) or "version" not in data:
                return False, "agent-manifest.json must be a mapping with a version"
        elif version.family == "image":
            common.image_registry().parse_image_manifest(load_json(path), common.rel(path))
        elif version.family == "block":
            common.nodes_blocks()["Block"].model_validate(load_json(path))
        elif version.family == "model":
            # Shape only; G19 validates the driver references against the registry.
            common.runtime_models()["parse_model_package"](load_yaml(path))
        elif version.family == "space":
            common.space_manifest()["SpaceManifest"].model_validate(load_json(path))
        return True, ""
    except Exception as exc:  # noqa: BLE001 — any parse failure is the finding
        return False, common.pretty_validation_error(exc)


def gate_g1_structure(ctx: Context) -> GateResult:
    result = GateResult(
        "G1",
        "every version dir has a valid release.yaml and a strictly-parsing manifest",
    )
    common.ensure_shared_utilities_on_path()
    from shared_utilities.release import ReleaseRecordError, parse_release_record

    for version in ctx.versions:
        result.checked += 1
        ok, msg = _parse_manifest(version)
        if not ok:
            result.add(version.manifest, msg)

        ry = version.release_yaml
        if not ry.is_file():
            result.add(version.dir, "missing release.yaml")
            continue
        try:
            ctx.records[version.dir] = parse_release_record(load_yaml(ry), path=rel(ry))
        except ReleaseRecordError as exc:
            result.add(ry, exc.detail)
        except Exception as exc:  # noqa: BLE001
            result.add(ry, f"unreadable: {exc}")
    return result


# ---------------------------------------------------------------------------
# G2 — monotonic: released_at non-decreasing with semver order within an artifact
# ---------------------------------------------------------------------------

G2Predicate = Literal["released_at", "supersedes"]
G2ExemptionKey = tuple[str, str, str, G2Predicate]

#: Predicate-level ceiling for immutable releases whose branch-local histories were
#: both valid before main combined them. Keys are
#: (path relative to extensions/, previous version, current version, predicate).
G2_EXEMPTIONS: dict[G2ExemptionKey, str] = {
    # Empty since every extension was reset to a single 1.0.0 version: there is no release
    # history left for a branch-union exemption to describe. Add an entry only with a reason.
}


def _artifact_path(ctx: Context, artifact: Artifact) -> str:
    return artifact.root.relative_to(ctx.extensions_root).as_posix()


def _g2_violates(
    predicate: G2Predicate, previous_version: str, previous_rec: Any, current: Any
) -> bool:
    if predicate == "released_at":
        return current.released_at < previous_rec.released_at
    return current.supersedes is not None and current.supersedes != previous_version.lstrip("v")


def _g2_message(predicate: G2Predicate, previous: Version, previous_rec: Any, current: Any) -> str:
    if predicate == "released_at":
        return (
            f"released_at {current.released_at} predates {previous.version} "
            f"({previous_rec.released_at}); a later version cannot be released earlier"
        )
    return (
        f"supersedes {current.supersedes} but the previous version directory is {previous.version}"
    )


def _check_g2_exemption_ceiling(ctx: Context, result: GateResult) -> None:
    artifacts = {_artifact_path(ctx, artifact): artifact for artifact in ctx.artifacts}
    for (path, previous_name, current_name, predicate), reason in G2_EXEMPTIONS.items():
        finding_path = f"extensions/{path}/{current_name}/release.yaml"
        if not reason.strip():
            result.add(finding_path, f"G2 exemption for {predicate} has no reason")
            continue

        artifact = artifacts.get(path)
        if artifact is None:
            result.add(finding_path, f"G2 exemption is missing artifact {path}")
            continue
        positions = {version.version: index for index, version in enumerate(artifact.versions)}
        missing = [name for name in (previous_name, current_name) if name not in positions]
        if missing:
            result.add(
                finding_path,
                f"G2 exemption is missing version(s) {', '.join(missing)} in {path}",
            )
            continue
        current_index = positions[current_name]
        if current_index == 0 or artifact.versions[current_index - 1].version != previous_name:
            actual_previous = (
                artifact.versions[current_index - 1].version if current_index > 0 else "<none>"
            )
            result.add(
                finding_path,
                f"G2 exemption is stale: previous version is {actual_previous}, not {previous_name}",
            )
            continue

        previous = artifact.versions[current_index - 1]
        current = artifact.versions[current_index]
        previous_rec = ctx.records.get(previous.dir)
        current_rec = ctx.records.get(current.dir)
        if previous_rec is None or current_rec is None:
            result.add(finding_path, "G2 exemption is missing a parsed release record")
            continue
        if not _g2_violates(predicate, previous.version, previous_rec, current_rec):
            result.add(finding_path, f"G2 exemption is nonviolating for predicate {predicate}")


def gate_g2_monotonic(ctx: Context) -> GateResult:
    result = GateResult("G2", "released_at is non-decreasing with semver order within an artifact")
    for artifact in ctx.artifacts:
        path = _artifact_path(ctx, artifact)
        prev: tuple[Version, Any] | None = None
        for version in artifact.versions:
            rec = ctx.records.get(version.dir)
            if rec is None:
                continue
            result.checked += 1
            if prev is not None:
                previous, previous_rec = prev
                for predicate in ("released_at", "supersedes"):
                    key: G2ExemptionKey = (
                        path,
                        previous.version,
                        version.version,
                        predicate,
                    )
                    if (
                        _g2_violates(predicate, previous.version, previous_rec, rec)
                        and not G2_EXEMPTIONS.get(key, "").strip()
                    ):
                        result.add(
                            version.release_yaml,
                            _g2_message(predicate, previous, previous_rec, rec),
                        )
            prev = (version, rec)

    _check_g2_exemption_ceiling(ctx, result)
    result.note = f"{len(G2_EXEMPTIONS)} reasoned predicate-level branch-union exemptions"
    return result


# ---------------------------------------------------------------------------
# G3 — plausible: not in the future, not before the repo, backfill only for old versions
# ---------------------------------------------------------------------------


def gate_g3_plausible(ctx: Context) -> GateResult:
    result = GateResult(
        "G3",
        "released_at is not in the future, not before the repo, and backfill is historical only",
    )
    for version in ctx.versions:
        rec = ctx.records.get(version.dir)
        if rec is None:
            continue
        result.checked += 1
        if rec.released_at > ctx.today:
            result.add(version.release_yaml, f"released_at {rec.released_at} is in the future")
        if rec.released_at < common.REPOSITORY_INCEPTION:
            result.add(
                version.release_yaml,
                f"released_at {rec.released_at} predates the repo's first commit "
                f"({common.REPOSITORY_INCEPTION})",
            )
        if rec.date_source.value == "git-backfill" and rec.released_at > common.CONTRACT_LANDED:
            result.add(
                version.release_yaml,
                f"date_source: git-backfill on a release dated {rec.released_at}, after the contract landed "
                f"({common.CONTRACT_LANDED}); new releases must be authored",
            )
    return result


# ---------------------------------------------------------------------------
# G8 — anti-regression: the parse actually carries released_at
# ---------------------------------------------------------------------------


def gate_g8_anti_regression(_ctx: Context) -> GateResult:
    result = GateResult(
        "G8",
        "a parsed release record demonstrably carries released_at under a forbid base",
    )
    common.ensure_shared_utilities_on_path()
    from shared_utilities.models import SourceManifestModel
    from shared_utilities.release import ReleaseRecord, parse_release_record

    result.checked = 1
    if (
        not issubclass(ReleaseRecord, SourceManifestModel)
        or ReleaseRecord.model_config.get("extra") != "forbid"
    ):
        result.add(
            "layers/shared-utilities/python/shared_utilities/release.py",
            "ReleaseRecord is not a forbid-base source model",
        )
    probe = parse_release_record(
        {
            "api_version": "medialake.release/v1",
            "released_at": "2026-01-02",
            "change_kind": "fix",
            "notes": "probe",
        }
    )
    if "released_at" not in probe.model_fields_set or probe.released_at != date(2026, 1, 2):
        result.add(
            "layers/shared-utilities/python/shared_utilities/release.py",
            "released_at did not survive parsing",
        )
    return result


# ---------------------------------------------------------------------------
# G11 — generated files: committed schema docs equal the generated output
# ---------------------------------------------------------------------------

GENERATED_DOCS: dict[str, Any] = {}  # filled lazily by _generated_docs()


def generated_docs() -> dict[Path, dict[str, Any]]:
    """Every generated doc: path → content (as it should be)."""
    common.ensure_shared_utilities_on_path()
    from shared_utilities.release import ReleaseRecord

    docs_api = common.REPO_ROOT / "docs" / "api"
    return {
        docs_api / "templates-manifests.schema.json": common.templates_models()[
            "build_source_manifest_schema"
        ](),
        docs_api / "release.schema.json": ReleaseRecord.model_json_schema(),
        docs_api / "node-manifest.schema.json": common.nodes_models()[
            "NodeVersionDefinition"
        ].model_json_schema(),
        docs_api / "image-manifest.schema.json": common.image_registry().IMAGE_MANIFEST_SCHEMA,
        docs_api / "models-manifests.schema.json": common.runtime_models()[
            "build_model_package_schema"
        ](),
        # Not under docs/: the sync step reads it at synth, and release bundles ship
        # without ``docs/`` (infra/tests/test_release_bundle_inputs.py).
        common.SPACE_MANIFEST_SCHEMA: common.space_manifest()["SpaceManifest"].model_json_schema(),
    }


def _node_reference_pages() -> dict[Path, str]:
    """The generated node reference as it should be (scripts/gen-node-reference.py)."""
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415

    path = common.REPO_ROOT / "scripts" / "gen-node-reference.py"
    spec = importlib.util.spec_from_file_location("_extlint_gen_node_reference", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.render_all()


def gate_g11_generated(_ctx: Context) -> GateResult:
    result = GateResult(
        "G11",
        "committed generated docs equal the generator's output (run `make gen-schemas`)",
    )
    for path, content in _node_reference_pages().items():
        result.checked += 1
        if not path.is_file():
            result.add(path, "missing; run `make gen-docs`")
        elif path.read_text(encoding="utf-8") != content:
            result.add(path, "stale; run `make gen-docs`")
    for path, expected in generated_docs().items():
        result.checked += 1
        if not path.is_file():
            result.add(path, "missing; run `make gen-schemas`")
            continue
        try:
            on_disk = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            result.add(path, f"not valid JSON: {exc}")
            continue
        if on_disk != expected:
            result.add(path, "stale; run `make gen-schemas`")
    return result


def write_generated_docs() -> list[Path]:
    written = []
    for path, content in generated_docs().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written


# ---------------------------------------------------------------------------
# G9 — semver: change_kind agrees with the version delta; breaking ⇔ kind; supersedes == previous
# ---------------------------------------------------------------------------


def gate_g9_semver(ctx: Context) -> GateResult:
    result = GateResult(
        "G9",
        "change_kind agrees with the version delta; supersedes names the previous version",
    )
    common.ensure_shared_utilities_on_path()
    from shared_utilities.release import ChangeKind, expected_change_kind

    for artifact in ctx.artifacts:
        prev: Version | None = None
        for version in artifact.versions:
            rec = ctx.records.get(version.dir)
            if rec is None:
                prev = version
                continue
            result.checked += 1
            if prev is not None:
                try:
                    allowed = expected_change_kind(
                        prev.version.lstrip("v"), version.version.lstrip("v")
                    )
                except ValueError as exc:
                    result.add(version.release_yaml, str(exc))
                    allowed = set()
                if allowed and rec.change_kind not in allowed:
                    result.add(
                        version.release_yaml,
                        f"change_kind {rec.change_kind.value!r} does not fit the delta {prev.version} → {version.version} "
                        f"(allowed: {sorted(k.value for k in allowed)})",
                    )
                if rec.supersedes is None:
                    result.add(
                        version.release_yaml,
                        f"supersedes is missing; previous version is {prev.version}",
                    )
            elif rec.change_kind is ChangeKind.BREAKING and not _replaces_removed_major(
                version.version
            ):
                result.add(version.release_yaml, "a first version cannot be a breaking change")
            prev = version
    return result


def _replaces_removed_major(version: str) -> bool:
    """Whether a directory's first version is past major 1.

    Its earlier majors were removed from the tree, so it is the breaking change that
    replaced them and its record may say so. A first version of major 0 or 1 has nothing
    to break.
    """
    major = version.lstrip("v").split(".", 1)[0]
    return major.isdigit() and int(major) > 1
