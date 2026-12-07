"""Build the platform seed bundle (``SeedBundleS3Uri``).

The bundle is one JSON document. CDK builds it at synth time, uploads it as an
asset, and passes its digest as ``SeedDigest``, so any content change re-runs
the seeder. Its sources are the files under ``bundle/``; the ``medialake-api``
tool catalogue is read from the gateway target's OpenAPI spec so the two can
never disagree.

Nothing here touches AWS. The handler only reads the built JSON.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

BUNDLE_DIR = Path(__file__).parent / "bundle"
REPO_ROOT = Path(__file__).resolve().parents[3]
#: The API's SKILL.md parser, so a seeded skill obeys the authored rules.
SKILL_MD_MODULE = REPO_ROOT / "backend" / "src" / "agents" / "domain" / "skill_md.py"


def _skill_md():
    import importlib.util
    import sys

    name = "_agents_skill_md"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SKILL_MD_MODULE)
    module = importlib.util.module_from_spec(spec)
    # A dataclass module resolves its own name in sys.modules while it runs.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: The gateway prefixes each target's tools with ``{target}___``.
GATEWAY_NAME_SEPARATOR = "___"
#: Bedrock's tool-name limit (constants ``TOOL_NAME_MAX_LENGTH``).
TOOL_NAME_MAX_LENGTH = 64

_WRITE_METHODS = {"post", "put", "patch", "delete"}


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _spec_tools(spec: dict[str, Any], target: str, approval_always: set[str]) -> list[dict]:
    tools: list[dict] = []
    for path, ops in sorted(spec.get("paths", {}).items()):
        for method, op in sorted(ops.items()):
            if not isinstance(op, dict) or "operationId" not in op:
                continue
            name = op["operationId"]
            gateway_name = f"{target}{GATEWAY_NAME_SEPARATOR}{name}"
            if len(gateway_name) > TOOL_NAME_MAX_LENGTH:
                raise ValueError(
                    f"gateway tool name {gateway_name!r} exceeds {TOOL_NAME_MAX_LENGTH}"
                )
            effect = "read" if method.lower() not in _WRITE_METHODS else "write"
            # A POST that only reads (search, a runnable-workflow lookup) is
            # still classed write here: the seed never under-classifies,
            # and an operator may narrow it later only through the classify route.
            approval = (
                "always" if name in approval_always else ("never" if effect == "read" else "policy")
            )
            entry = {
                "toolId": gateway_name,
                "version": "1",
                "serverId": target,
                "sourceName": name,
                "alias": None,
                "gatewayToolName": gateway_name,
                "description": op.get("description") or op.get("summary") or "",
                "inputSchema": _input_schema(op),
                "recordedEffectClass": effect,
                "recordedApprovalNeed": approval,
                "effectClass": effect,
                "approvalNeed": approval,
                "status": "active",
                "route": {"method": method.upper(), "path": path},
            }
            entry["digest"] = _digest(json.dumps(entry, sort_keys=True))
            tools.append(entry)
    return tools


def _input_schema(op: dict[str, Any]) -> dict[str, Any]:
    body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
    params = {
        p["name"]: p.get("schema", {"type": "string"})
        for p in op.get("parameters", [])
        if isinstance(p, dict) and "name" in p
    }
    if body and not params:
        return body
    schema: dict[str, Any] = {"type": "object", "properties": dict(params)}
    required = [
        p["name"] for p in op.get("parameters", []) if isinstance(p, dict) and p.get("required")
    ]
    if required:
        schema["required"] = required
    if body:
        schema["properties"]["body"] = body
    return schema


def _resolve_profiles(
    profiles: list[dict[str, Any]],
    resolve_model_id: Callable[[str], str | None],
    dropped: list[str],
) -> list[dict[str, Any]]:
    """Map each profile's model ids through ``resolve_model_id``.

    A profile whose primary id does not resolve is left out, and so is a fallback
    that does not; every id left out is appended to ``dropped``.
    """
    resolved = []
    for p in profiles:
        primary = resolve_model_id(p["providerModelId"])
        if primary is None:
            dropped.append(p["providerModelId"])
            continue
        fallbacks = []
        for f in p["fallbackProviderModelIds"]:
            r = resolve_model_id(f)
            if r is None:
                dropped.append(f)
            else:
                fallbacks.append(r)
        resolved.append({**p, "providerModelId": primary, "fallbackProviderModelIds": fallbacks})
    return resolved


def _with_default_profile(manifest: dict[str, Any], model_id: str) -> dict[str, Any]:
    """``manifest`` with every seeded agent defaulting to ``model_id``'s profile."""
    profile_id = next(
        (m["id"] for m in manifest["modelProfiles"] if m["providerModelId"] == model_id), None
    )
    if profile_id is None:
        raise ValueError(f"no seeded model profile for the default model {model_id!r}")

    def retarget(agent: dict[str, Any]) -> dict[str, Any]:
        if agent["defaultModelProfileId"] == profile_id:
            return agent
        return {
            **agent,
            "defaultModelProfileId": profile_id,
            "version": f"{agent['version']}+{profile_id}",
        }

    return {
        **manifest,
        "interfaceAgent": retarget(manifest["interfaceAgent"]),
        "specialists": [retarget(sp) for sp in manifest.get("specialists") or []],
    }


def build_bundle(
    bundle_dir: Path = BUNDLE_DIR,
    repo_root: Path = REPO_ROOT,
    *,
    resolve_model_id: Callable[[str], str | None] | None = None,
    dropped: list[str] | None = None,
    default_model_id: str | None = None,
) -> dict[str, Any]:
    """The seed bundle as a dict (deterministic for the same sources).

    The manifest's model profiles carry bare model ids. ``resolve_model_id`` maps
    each one to the id to invoke from the deployment Region (None = no profile
    there); without it the ids stay as authored. The ids left out are appended to
    ``dropped`` when it is given.

    ``default_model_id`` is the bare id of the deployment's ``default_claude_model``.
    The seeded agents' default profile becomes the manifest profile for that model.
    A choice other than the manifest's default seeds the versions as
    ``<version>+<profile id>``: a version is immutable (ENT-028), so the same
    version cannot carry a different default in another deployment, or after the
    setting changes.
    """
    manifest = yaml.safe_load((bundle_dir / "manifest.yaml").read_text())
    if default_model_id is not None:
        manifest = _with_default_profile(manifest, default_model_id)
    target = manifest["gatewayTarget"]
    spec = json.loads((repo_root / manifest["gatewaySpec"]).read_text())
    tools = _spec_tools(spec, target, set(manifest.get("approvalAlways", [])))
    tool_ids = {t["sourceName"]: t["toolId"] for t in tools}

    skill_md = _skill_md()
    gateway_names = set(tool_ids.values())
    skills = []
    for s in manifest["skills"]:
        skill_dir = bundle_dir / "skills" / s["name"]
        parsed = skill_md.parse((skill_dir / "SKILL.md").read_text())
        if parsed.name != s["name"]:
            raise ValueError(f"skills/{s['name']}/SKILL.md is named {parsed.name}")
        unknown = [t for t in parsed.allowed_tools if t not in gateway_names]
        if unknown:
            raise ValueError(f"skill {s['name']} names tools the gateway spec lacks: {unknown}")
        references = skill_md.check_references(
            [
                {"path": f"references/{p.name}", "content": p.read_text()}
                for p in sorted((skill_dir / "references").glob("*"))
                if p.is_file()
            ]
            if (skill_dir / "references").is_dir()
            else []
        )
        version = {
            "skillId": s["name"],
            "version": s["version"],
            "description": parsed.description,
            "instructions": parsed.instructions,
            "references": references,
            "requestedToolIds": list(parsed.allowed_tools),
            "license": parsed.license,
            "compatibility": parsed.compatibility,
            "metadata": dict(parsed.metadata),
        }
        version["digest"] = _digest(json.dumps(version, sort_keys=True))
        skills.append({"skillId": s["name"], "name": s["name"], "version": version})

    agent = manifest["interfaceAgent"]
    instructions = (bundle_dir / agent["instructionsFile"]).read_text().strip()
    direct = (
        [t["toolId"] for t in tools]
        if agent["directTools"] == "all-medialake-api"
        else list(agent["directTools"])
    )
    known_skills = {s["skillId"]: s["version"]["version"] for s in skills}
    version = {
        "version": agent["version"],
        "instructions": instructions,
        "supportedModels": agent["supportedModels"],
        "acceptsUserSuppliedTools": bool(agent["acceptsUserSuppliedTools"]),
        "defaultModelProfileId": agent["defaultModelProfileId"],
        "limits": agent["limits"],
        "skillRefs": [{"skillId": s, "version": known_skills[s]} for s in agent["skills"]],
        "directToolIds": direct,
    }
    version["digest"] = _digest(json.dumps(version, sort_keys=True))

    profiles = [
        {
            "modelProfileId": m["id"],
            "displayName": m["displayName"],
            "providerModelId": m["providerModelId"],
            "fallbackProviderModelIds": m.get("fallbackProviderModelIds", []),
            "modalities": m.get("modalities", ["text"]),
            "chat": m.get("chat", True),
        }
        for m in manifest["modelProfiles"]
    ]
    unresolved: list[str] = []
    if resolve_model_id is not None:
        profiles = _resolve_profiles(profiles, resolve_model_id, unresolved)
        if dropped is not None:
            dropped.extend(unresolved)
    if version["defaultModelProfileId"] not in {p["modelProfileId"] for p in profiles}:
        raise ValueError(
            "the interface agent's default model profile is not seeded"
            + (
                f" (no inference profile in this Region for {unresolved}; choose a "
                "default_claude_model the Region serves, set bedrock_geography: global, "
                "or deploy to a Region the model serves)"
                if unresolved
                else ""
            )
        )

    specialists = []
    for sp in manifest.get("specialists") or []:
        sv = {
            "version": sp["version"],
            "instructions": (bundle_dir / sp["instructionsFile"]).read_text().strip(),
            "supportedModels": sp["supportedModels"],
            "acceptsUserSuppliedTools": False,
            "defaultModelProfileId": sp["defaultModelProfileId"],
            "limits": sp["limits"],
            "skillRefs": [],
            "directToolIds": [],
        }
        sv["digest"] = _digest(json.dumps(sv, sort_keys=True))
        if sv["defaultModelProfileId"] not in {p["modelProfileId"] for p in profiles}:
            raise ValueError(f"specialist {sp['key']}'s default model profile is not seeded")
        specialists.append(
            {
                "key": sp["key"],
                "agentIdEnv": sp["agentIdEnv"],
                "displayName": sp["displayName"],
                "runtimeProfile": sp["runtimeProfile"],
                "capabilities": list(sp["capabilities"]),
                "version": sv,
            }
        )

    return {
        "schemaVersion": manifest["schemaVersion"],
        "interfaceAgent": {"displayName": agent["displayName"], "version": version},
        "specialists": specialists,
        "skills": skills,
        "retiredSkills": list(manifest.get("retiredSkills") or []),
        "tools": {"serverId": target, "entries": tools},
        "modelProfiles": profiles,
    }


def bundle_bytes(bundle: dict[str, Any] | None = None) -> bytes:
    """Canonical JSON: the uploaded object and the digest input."""
    return json.dumps(bundle or build_bundle(), sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def bundle_digest(data: bytes | None = None) -> str:
    """The ``SeedDigest`` of the bundle bytes."""
    return hashlib.sha256(data if data is not None else bundle_bytes()).hexdigest()
