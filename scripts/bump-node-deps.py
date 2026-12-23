#!/usr/bin/env python3
"""Cut the template releases a node minor requires (R15); ``--check`` is gate G14.

Patches flow automatically (``~x.y.z`` ranges, R8/R14). A node *minor* does not
move a template until the template says so — and saying so is a release. This
tool authors that release so choosing ``~`` costs review time, not typing:

    python scripts/bump-node-deps.py --check        # report templates behind a node minor (G14)
    python scripts/bump-node-deps.py --write        # cut the releases
    python scripts/bump-node-deps.py --write --only default-video-pipeline
    python scripts/bump-node-deps.py --write --floors   # also raise patch floors

``--floors`` additionally treats a template whose body pins a node BELOW its newest
patch as behind, so the release moves the tested floor up to that patch. Patches
already reach deployed pipelines through the ``~`` range; this records the version
the template was tested with. ``--check`` (G14) never uses it.

For each shipped pipeline template (newest version per id), for each node type
in its body: the range is ``versionRange`` or ``~version``; the newest shipped
node version of that type is looked up; if it is outside the range the template
is *behind*. ``--write`` then creates ``<template>/<next-patch>/``:

- ``manifest.yaml`` copied, ``spec.declared_version`` bumped, YAML header trimmed
  to the two-line boilerplate;
- ``body.json`` copied with every instance of the node type set to the newest
  version (uniform per type, so PIPE_MIXED_NODE_VERSIONS cannot arise);
- ``release.yaml`` with ``change_kind: dependency-bump``, ``supersedes``, today's
  date (``authored``), and ``notes`` composed from the adopted node versions'
  own release notes.

It never edits an existing version directory (release records are immutable),
never touches a template whose range already admits the newest version, and
skips a template whose newest release carries ``pin_reason`` (a deliberate hold).
It also skips every pipeline ``extensions/templates/unmaintained.yaml`` lists: such a
pipeline stays in the repository but is never published and gets no new release, so
no bump is cut for it and G14 (which runs :func:`plan_all`) does not report it.
Node releases of kind ``feature`` are flagged in the summary: an output may have
changed shape, so the body references deserve a human look before merge.

Run through backend's uv env (pydantic + pyyaml):
    cd backend && uv run --extra dev python ../scripts/bump-node-deps.py --check
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml


class _Literal(str):
    """Dump as a YAML literal block (``|``) so notes stay readable in the file."""


yaml.SafeDumper.add_representer(
    _Literal,
    lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style="|"),
)

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "layers" / "shared-utilities" / "python"))

from extlint.discovery import Artifact, iter_artifacts  # noqa: E402
from shared_utilities.release import parse_release_record  # noqa: E402


def _node_ranges():
    path = REPO_ROOT / "backend" / "src" / "pipelines" / "domain" / "node_ranges.py"
    spec = importlib.util.spec_from_file_location("_bump_node_ranges", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


NR = _node_ranges()


def _template_sources():
    """``infra/template_sources.py``, loaded by path: it imports only the standard library
    (``yaml`` lazily), so the catalog seeder's own reader of the unmaintained registry is
    used here rather than a copy of it."""
    path = REPO_ROOT / "infra" / "template_sources.py"
    spec = importlib.util.spec_from_file_location("_bump_template_sources", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _unmaintained_pipelines() -> frozenset[str]:
    """Resource ids ``extensions/templates/unmaintained.yaml`` lists (none when it is absent).

    A malformed registry raises, as it does for the seeder, rather than being read as empty.
    """
    return _template_sources().unmaintained_templates(REPO_ROOT).resources


@dataclass
class Behind:
    template_id: str
    version: str
    node_type: str
    current_range: str
    newest: str
    node_change_kind: str
    node_notes: str
    #: Configuration keys the body sets that the candidate no longer declares. Non-empty
    #: means adopting it is authoring work: the body has to be rewritten first.
    dropped_inputs: list[str] = field(default_factory=list)


def _declared_parameters(version_dir: Path) -> set[str]:
    """Top-level parameter names a node version declares (R4)."""
    manifest = version_dir / "node-manifest.json"
    if not manifest.is_file():
        return set()
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return {
        str(prm.get("name"))
        for prm in (data.get("parameters") or [])
        if prm.get("name")
    }


def _declared_input_handles(version_dir: Path) -> set[str]:
    """Input handle names a node version declares (the edge targets it accepts)."""
    manifest = version_dir / "node-manifest.json"
    if not manifest.is_file():
        return set()
    data = json.loads(manifest.read_text(encoding="utf-8"))
    conns = data.get("connections") or {}
    return {str(i.get("name")) for i in (conns.get("inputs") or []) if i.get("name")}


def dropped_handles_in_use(
    body: dict, instance_id: str, candidate_dir: Path
) -> list[str]:
    """Edge target handles on this instance that the candidate version no longer declares.

    Parameters are only half the contract: ``transcribe-audio`` 1.4.x replaced its
    ``completion`` input with ``audio`` — a *handle* change no parameter comparison can
    see — so an automated bump left two pipelines wired to a handle that no longer
    existed. Adopting that is a graph rewrite, not a bump.
    """
    declared = _declared_input_handles(candidate_dir)
    if not declared:
        return []
    used = {
        str(e.get("targetHandle"))
        for e in (body.get("edges") or [])
        if e.get("target") == instance_id and e.get("targetHandle")
    }
    return sorted(used - declared)


def dropped_inputs_in_use(
    body_node: dict, current_dir: Path | None, candidate_dir: Path
) -> list[str]:
    """Configuration keys this body sets that the candidate version no longer declares.

    A minor is supposed to be additive, but a version number is a claim, not proof:
    ``update-asset-metadata`` 1.1.0 deleted ``updateAsset`` / ``updateRepresentation``
    and shipped as a minor, so an automated bump produced four pipelines that deployed
    and then failed at run time. Adopting a version that drops an input a body relies on
    is authoring work — the body has to be rewritten — so it is never a bump.

    Compared against the CANDIDATE's declared parameters only: a key the body sets that
    the new version does not know is the failure mode, whether or not the old version
    declared it (``label`` and friends are excluded as universal instance metadata).
    """
    declared = _declared_parameters(candidate_dir)
    if not declared:
        return []
    if current_dir is not None and not _declared_parameters(current_dir):
        return []  # nothing to compare against
    used = {str(k) for k in (body_node.get("configuration") or {})}
    return sorted(used - declared - _INSTANCE_KEYS)


#: Keys every node instance may carry regardless of its parameters: instance metadata,
#: and the launch declarations a TRIGGER node carries for the platform (runnable
#: discovery and run groups read them; the node handler never does), so a node version
#: that does not list them as parameters is not dropping them. ``join_policy`` is read by
#: the compiler (``domain.join_policies``).
_INSTANCE_KEYS = {
    "label",
    "note",
    "notes",
    "description",
    "accepts",
    "accepts_subjects",
    "subjectKinds",
    "trigger_form",
    "join_policy",
    "on_failure",
}


@dataclass
class Plan:
    template: Artifact
    newest_version: str
    next_version: str
    behind: list[Behind] = field(default_factory=list)
    #: Node types with a newer *major* available. Not bumpable by this tool: a major
    #: is a breaking change by contract (G9) and the body must be re-authored.
    majors: list[Behind] = field(default_factory=list)
    held: str | None = None  # pin_reason text when deliberately behind


def _semver_key(v: str) -> tuple[int, int, int]:
    return tuple(int(x) for x in v.split("-")[0].split(".")[:3])  # type: ignore[return-value]


def _next_patch(version: str) -> str:
    a, b, c = _semver_key(version)
    return f"{a}.{b}.{c + 1}"


def _load_release(version_dir: Path) -> dict:
    return (
        yaml.safe_load((version_dir / "release.yaml").read_text(encoding="utf-8")) or {}
    )


def _shipped_nodes() -> dict[str, list[tuple[str, Path]]]:
    out: dict[str, list[tuple[str, Path]]] = {}
    for a in iter_artifacts(REPO_ROOT / "extensions"):
        if a.family == "node":
            out[a.artifact_id] = [(v.version, v.dir) for v in a.versions]
    return out


#: Config keys a node MAJOR removed, by (node_type, major). ``--adopt-major`` applies
#: them when it rewrites a body, so a template adopting the major does not carry
#: parameters the node no longer declares (the manifest conformance test would refuse).
#: Prompt Service v3: the prompt binding is a major range, a label
#: or an exact version instead of an alias; ``slots`` becomes ``variables``; variables the
#: node supplies itself (``image``, the shot-window set) are no longer mapped; ``imageSlot``
#: and the segment-duration knobs are gone. ``prompt_major`` is the major the shipped
#: prompt the node binds now lives at, for the default range.
_V3_SUPPLIED: dict[str, frozenset[str]] = {
    "analyze-image": frozenset({"image", "image_url"}),
    "read-lower-thirds": frozenset({"image", "image_url"}),
    "analyze-shot-window": frozenset(
        {"frames", "labels", "window_index", "required_shot_ids", "context_shot_id", "transcript"}
    ),
}


def _shipped_prompt_major(prompt_id: str) -> int | None:
    """The major of the newest shipped prompt ``prompt_id`` names, by slug or by a
    ``{{ref:logical.id}}`` through the package manifests; None for a tenant prompt."""
    prompts_root = REPO_ROOT / "extensions" / "templates" / "resources" / "prompts"
    m = re.fullmatch(r"\{\{\s*ref:\s*([\w.]+)\s*\}\}", prompt_id)
    slug = prompt_id
    if m:
        for manifest in (REPO_ROOT / "extensions" / "templates" / "packages").glob("*/*/manifest.yaml"):
            data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
            for r in ((data.get("spec") or {}).get("resources")) or []:
                if r.get("kind") == "prompt" and r.get("logical_id") == m.group(1):
                    slug = str(r.get("resource_ref"))
    root = prompts_root / slug
    if not root.is_dir():
        return None
    versions = [p.name for p in root.iterdir() if p.is_dir() and p.name[:1].isdigit()]
    return _semver_key(max(versions, key=_semver_key))[0] if versions else None


def _prompts_v3_migration(prompt_major: int):
    def migrate(config: dict) -> None:
        prompt = config.get("prompt") if isinstance(config.get("prompt"), dict) else None
        if prompt is not None:
            prompt.pop("alias", None)
            if not any(prompt.get(k) for k in ("range", "label", "version")):
                shipped = _shipped_prompt_major(str(prompt.get("promptId") or ""))
                prompt["range"] = f"^{shipped if shipped is not None else prompt_major}"
        if "slots" in config:
            slots = config.pop("slots")
            variables = dict(slots) if isinstance(slots, dict) else {}
            for name in _V3_SUPPLIED.get(config.get("_node_type", ""), ()):
                variables.pop(name, None)
            config["variables"] = variables
        for key in ("imageSlot", "minSegmentDurationSec", "maxSegmentDurationSec"):
            config.pop(key, None)

    return {"rewrite_config": migrate}


MAJOR_MIGRATIONS: dict[tuple[str, int], dict] = {
    # 3.0.0: the prompt is the contribution's snapshot, never hand-wired.
    ("update-asset-metadata", 3): {
        "drop_config_keys": ["producerPromptId", "producerPromptVersion"]
    },
    ("analyze-image", 2): _prompts_v3_migration(2),
    ("analyze-text", 2): _prompts_v3_migration(2),
    ("generate-text", 2): _prompts_v3_migration(2),
    ("read-lower-thirds", 2): _prompts_v3_migration(2),
    ("content-routing-classify", 3): _prompts_v3_migration(2),
    ("analyze-shot-window", 2): _prompts_v3_migration(3),
    ("analyze-video", 2): _prompts_v3_migration(3),
    ("agent-task", 3): _prompts_v3_migration(2),
}


def _adopt_majors_of(argv_values: list[str] | None) -> dict[str, str]:
    """``node_type=version`` pairs from ``--adopt-major``."""
    out: dict[str, str] = {}
    for item in argv_values or []:
        node_type, _, version = item.partition("=")
        if not node_type or not version:
            raise SystemExit(f"--adopt-major expects node_type=version, got {item!r}")
        out[node_type] = version
    return out


def plan_all(
    only: str | None = None,
    adopt_majors: dict[str, str] | None = None,
    floors: bool = False,
) -> list[Plan]:
    adopt_majors = adopt_majors or {}
    nodes = _shipped_nodes()
    unmaintained = _unmaintained_pipelines()
    plans: list[Plan] = []
    for a in iter_artifacts(REPO_ROOT / "extensions"):
        if a.family != "resource" or a.root.parent.name != "pipelines":
            continue
        if a.artifact_id in unmaintained:
            continue
        if only and a.artifact_id != only:
            continue
        newest = a.versions[-1]
        body_path = newest.dir / "body.json"
        if not body_path.is_file():
            continue
        body = json.loads(body_path.read_text(encoding="utf-8"))
        plan = Plan(
            template=a,
            newest_version=newest.version,
            next_version=_next_patch(newest.version),
        )
        release = _load_release(newest.dir)
        if release.get("pin_reason"):
            plan.held = str(release["pin_reason"])
        seen: set[str] = set()
        for node in body.get("nodes") or []:
            node_type = node.get("nodeType")
            if not node_type or node_type in seen:
                continue
            seen.add(node_type)
            rng = node.get("versionRange") or (
                NR.default_range_for(node["version"]) if node.get("version") else None
            )
            if not rng or node_type not in nodes:
                continue
            current_major = (
                _semver_key(node["version"])[0] if node.get("version") else None
            )
            same_major = [
                t
                for t in nodes[node_type]
                if current_major is None or _semver_key(t[0])[0] == current_major
            ]
            newest_node, newest_dir = max(
                nodes[node_type], key=lambda t: _semver_key(t[0])
            )
            if same_major:
                newest_same, newest_same_dir = max(
                    same_major, key=lambda t: _semver_key(t[0])
                )
            else:
                newest_same, newest_same_dir = newest_node, newest_dir
            below_floor = (
                floors
                and node.get("version")
                and NR.satisfies(rng, newest_same)
                and _semver_key(node["version"]) < _semver_key(newest_same)
            )
            if below_floor:
                node_release = _load_release(newest_same_dir)
                plan.behind.append(
                    Behind(
                        template_id=a.artifact_id,
                        version=newest.version,
                        node_type=node_type,
                        current_range=rng,
                        newest=newest_same,
                        node_change_kind=str(node_release.get("change_kind", "")),
                        node_notes=str(node_release.get("notes", "")).strip(),
                    )
                )
            elif not NR.satisfies(rng, newest_same):
                node_release = _load_release(newest_same_dir)
                current_dir = next(
                    (d for v, d in nodes[node_type] if v == node.get("version")), None
                )
                dropped = dropped_inputs_in_use(node, current_dir, newest_same_dir)
                dropped += [
                    f"handle:{h}"
                    for h in dropped_handles_in_use(
                        body, str(node.get("instanceId")), newest_same_dir
                    )
                ]
                target = plan.majors if dropped else plan.behind
                target.append(
                    Behind(
                        template_id=a.artifact_id,
                        version=newest.version,
                        node_type=node_type,
                        current_range=rng,
                        newest=newest_same,
                        node_change_kind=str(node_release.get("change_kind", "")),
                        node_notes=str(node_release.get("notes", "")).strip(),
                        dropped_inputs=dropped,
                    )
                )
            if _semver_key(newest_node)[0] != _semver_key(newest_same)[0]:
                node_release = _load_release(newest_dir)
                if adopt_majors.get(node_type) == newest_node:
                    # Authored adoption of a major: treated as a bump, with the
                    # major's config migration applied when the body is written.
                    plan.behind.append(
                        Behind(
                            template_id=a.artifact_id,
                            version=newest.version,
                            node_type=node_type,
                            current_range=rng,
                            newest=newest_node,
                            node_change_kind=str(node_release.get("change_kind", "")),
                            node_notes=str(node_release.get("notes", "")).strip(),
                        )
                    )
                    continue
                plan.majors.append(
                    Behind(
                        template_id=a.artifact_id,
                        version=newest.version,
                        node_type=node_type,
                        current_range=rng,
                        newest=newest_node,
                        node_change_kind=str(node_release.get("change_kind", "")),
                        node_notes=str(node_release.get("notes", "")).strip(),
                    )
                )
        if plan.behind or plan.majors:
            plans.append(plan)
    return plans


_HEADER = "# Standalone resource: {name} (StandaloneResource source manifest).\n# Conforms to docs/api/templates-manifests.schema.json (kind: StandaloneResource).\n"


def write_release(plan: Plan) -> Path:
    src = plan.template.versions[-1].dir
    dst = plan.template.root / plan.next_version
    if dst.exists():
        raise FileExistsError(
            f"{dst} already exists — release records are immutable; bump again"
        )
    dst.mkdir(parents=True)

    # manifest: bump declared_version, refresh header
    manifest_text = (src / "manifest.yaml").read_text(encoding="utf-8")
    body_lines = list(manifest_text.splitlines(keepends=True))
    while body_lines and body_lines[0].startswith("#"):
        body_lines.pop(0)
    manifest_body = "".join(body_lines).lstrip("\n")
    manifest_body = re.sub(
        r"(?m)^(\s*declared_version:\s*)['\"]?[0-9][^'\"\n]*['\"]?\s*$",
        rf"\g<1>{plan.next_version}",
        manifest_body,
        count=1,
    )
    # spec.source.repo_path names this version's own directory (test_pipeline_trigger_filters)
    manifest_body = re.sub(
        rf"(?m)^(\s*repo_path:\s*)(['\"]?)(.*?)/{re.escape(plan.newest_version)}(['\"]?)\s*$",
        rf"\g<1>\g<2>\g<3>/{plan.next_version}\g<4>",
        manifest_body,
        count=1,
    )
    # spec.compatibility_waivers describe the changes the PREDECESSOR made against its own
    # predecessor; a pin bump makes none of them, and test_shipped_releases_honour_semver
    # rejects a waiver that matches no detected change. Never carry them forward.
    manifest_body = re.sub(
        r"(?m)^(?P<i>[ ]*)compatibility_waivers:[ ]*\n(?:(?P=i)[ ]+\S.*\n|(?P=i)-[ ].*\n|[ ]*\n)*",
        "",
        manifest_body,
        count=1,
    )
    data = yaml.safe_load(manifest_body)
    name = (data.get("metadata") or {}).get("name", plan.template.artifact_id)
    (dst / "manifest.yaml").write_text(
        _HEADER.format(name=name) + manifest_body, encoding="utf-8"
    )

    # body: move every instance of each behind node type to the newest version
    body = json.loads((src / "body.json").read_text(encoding="utf-8"))
    targets = {b.node_type: b.newest for b in plan.behind}
    for node in body.get("nodes") or []:
        t = node.get("nodeType")
        if t in targets:
            node["version"] = targets[t]
            if node.get("versionRange"):
                node["versionRange"] = NR.default_range_for(targets[t])
            migration = MAJOR_MIGRATIONS.get((t, _semver_key(targets[t])[0]))
            if migration:
                config = node.get("configuration")
                if isinstance(config, dict):
                    for key in migration.get("drop_config_keys", []):
                        config.pop(key, None)
                    rewrite = migration.get("rewrite_config")
                    if rewrite is not None:
                        config["_node_type"] = t
                        rewrite(config)
                        config.pop("_node_type", None)
    body_text = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    (dst / "body.json").write_text(body_text, encoding="utf-8")
    # A variable whose ONLY references were in config a migration dropped is
    # removed from the manifest (the variable lint refuses an unused variable).
    # Variables the body never referenced (display-name channel) are untouched.
    source_text = (src / "body.json").read_text(encoding="utf-8")
    unused = [
        v
        for v in re.findall(
            r"(?m)^\s*- name:\s*([A-Za-z_][A-Za-z0-9_]*)\s*$", manifest_body
        )
        if f"${{{v}}}" in source_text and f"${{{v}}}" not in body_text
    ]
    if unused:
        data = yaml.safe_load(manifest_body)
        spec = data.get("spec") or {}
        variables = spec.get("variables")
        if isinstance(variables, list):
            spec["variables"] = [v for v in variables if v.get("name") not in unused]
            manifest_body = yaml.safe_dump(
                data, sort_keys=False, allow_unicode=True, width=88
            )
            (dst / "manifest.yaml").write_text(
                _HEADER.format(name=name) + manifest_body, encoding="utf-8"
            )

    # other files in the version dir (prompt.json etc.) travel unchanged
    for extra in src.iterdir():
        if (
            extra.name not in ("manifest.yaml", "body.json", "release.yaml")
            and extra.is_file()
        ):
            (dst / extra.name).write_bytes(extra.read_bytes())

    # release record
    lines = [
        "Adopts newer node versions (generated by scripts/bump-node-deps.py; body unchanged except node pins):",
        "",
    ]
    for b in plan.behind:
        lines.append(
            f"- `{b.node_type}` {b.current_range} → {b.newest} ({b.node_change_kind})"
        )
        if b.node_notes:
            # First substantive line of the node's own notes; skip the backfill inference line.
            substantive = [
                ln.strip()
                for ln in b.node_notes.splitlines()
                if ln.strip() and not ln.strip().startswith("(Backfilled")
            ]
            if substantive:
                lines.append(f"  {substantive[0]}")
    record = {
        "api_version": "medialake.release/v1",
        "released_at": datetime.now(UTC).date(),
        "date_source": "authored",
        "change_kind": "dependency-bump",
        "breaking": False,
        "supersedes": plan.newest_version,
        "notes": _Literal("\n".join(lines) + "\n"),
    }
    parse_release_record(
        {**record, "released_at": record["released_at"].isoformat()},
        path=str(dst / "release.yaml"),
    )
    text = yaml.safe_dump(record, sort_keys=False, allow_unicode=True, width=88)
    (dst / "release.yaml").write_text(text, encoding="utf-8")
    return dst


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--check",
        action="store_true",
        help="G14: fail if any template is behind without a pin_reason",
    )
    ap.add_argument(
        "--write", action="store_true", help="cut the dependency-bump releases"
    )
    ap.add_argument("--only", default=None, help="template id filter")
    ap.add_argument(
        "--floors",
        action="store_true",
        help="with --write: also raise a node pinned below its newest patch (not used by --check)",
    )
    ap.add_argument(
        "--adopt-major",
        action="append",
        default=None,
        metavar="NODE=VERSION",
        help=(
            "author the adoption of a node MAJOR as a bump (repeatable), applying the "
            "major's config migration from MAJOR_MIGRATIONS to every instance"
        ),
    )
    args = ap.parse_args(argv)

    if args.floors and args.check:
        raise SystemExit(
            "--floors is a --write option; G14 (--check) judges ranges only"
        )
    if args.only and args.only in _unmaintained_pipelines():
        print(
            f"{args.only} is listed in extensions/templates/unmaintained.yaml: it gets no "
            "release, so nothing is checked or cut for it"
        )
        return 0
    plans = plan_all(
        args.only, adopt_majors=_adopt_majors_of(args.adopt_major), floors=args.floors
    )
    behind = [p for p in plans if p.behind and not p.held]
    held = [p for p in plans if p.behind and p.held]
    with_majors = [p for p in plans if p.majors]

    for p in plans:
        tag = "HELD  " if p.held else ("BEHIND" if p.behind else "MAJOR ")
        print(f"{tag} {p.template.artifact_id}@{p.newest_version}")
        for b in p.behind:
            flag = (
                "  ⚠ feature — check body references"
                if b.node_change_kind == "feature"
                else ""
            )
            print(
                f"    {b.node_type}: {b.current_range} → {b.newest} [{b.node_change_kind}]{flag}"
            )
        for b in p.majors:
            if b.dropped_inputs:
                print(
                    f"    {b.node_type}: {b.current_range} → {b.newest} "
                    f"[{b.node_change_kind}] DROPS INPUTS IN USE "
                    f"({', '.join(b.dropped_inputs)}) — rewrite the body, do not bump"
                )
                continue

            print(
                f"    {b.node_type}: newer major {b.newest} available — needs authoring, not a bump"
            )
        if p.held:
            print(f"    pin_reason: {p.held}")

    if args.write:
        for p in behind:
            dst = write_release(p)
            print(f"wrote {dst.relative_to(REPO_ROOT)}")
        print(f"\n{len(behind)} release(s) written; {len(held)} held")
        return 0

    print(
        f"\n{len(behind)} template(s) behind a node minor; {len(held)} held by pin_reason; "
        f"{len(with_majors)} with a newer node major to author"
    )
    if args.check:
        return 1 if behind else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
