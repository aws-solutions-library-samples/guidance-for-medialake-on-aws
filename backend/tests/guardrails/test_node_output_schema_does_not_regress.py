"""Guardrail: a node version must not declare fewer outputs than its predecessor in a major.

WHY THIS IS A GUARDRAIL AND NOT A CONVENTION
--------------------------------------------
Gate G15 (``scripts/extlint/gates_handles.py``) resolves every shipped
``{{nodes.<alias>.output.<path>}}`` reference against the producer version's declared
``output_schema``. A version that declares nothing cannot be checked; G15 now fails a
reference into one unless it is on the frozen, shrink-only backlog
(``scripts/extlint/g15_pending_output_schemas.json``). That closes a NEW version with no
declaration — but not a new version that declares LESS than its predecessor, which G15
cannot see: it checks references, and a dropped path nobody references yet is invisible
to it until a body adopts the version and reads the path.

Before the backlog was frozen, a version that forgot its declaration switched G15 off
for every body that adopted it, silently.

That is not hypothetical. Three node versions once shipped with an empty
``output_schema`` while their predecessor declared one (``build-diarization-output``,
``audio-normalize`` and ``representation-register``); one of them left 26 references across
four shipped bodies unchecked.

Each happened the same way: the one-shot authoring script
ran over the versions that existed on main,
and a version cut elsewhere never passed through it.

WHAT IT CHECKS
--------------
Within one MAJOR, a version's declared output paths must be a superset of the previous
version's. This is the output-side mirror of the rule main already enforces for inputs in
``scripts/bump-node-deps.py`` (722b713aa: "Refuse to auto-bump a node minor that drops an
input in use"): a minor is a promise of additivity, and dropping an output a consumer reads
breaks that promise exactly as dropping an input does. A new major may change the contract.

It does NOT check that the declaration matches the handler. That is a runtime question and
lives in each node's own suite, through
``medialake_node_core.output_contract.assert_output_matches_manifest``; which versions must
run it is enforced by ``extensions/nodes/tests/test_declared_outputs_are_checked_against_the_handler.py``.
The checks compose: this one stops a declaration disappearing; those stop it lying.

EXEMPTIONS
----------
Keyed by ``(node_id, from_version, to_version)`` with a reason, under the ceiling convention
used by ``scripts/ci/backend-domain-tests.sh``: entries may be removed, adding one is a
decision to justify in review. The legitimate reason is a predecessor path that was a
GHOST — declared, never emitted — being corrected in the successor. Removing a ghost from
the older version as well is better, and is what was done for update-asset-metadata and
representation-register, so this list starts empty.
"""

from __future__ import annotations

import json
import pathlib
from collections import defaultdict
from itertools import pairwise

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "extensions" / "nodes"

EXEMPTIONS: dict[tuple[str, str, str], str] = {}


def _semver(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _output_paths(manifest: dict) -> set[str]:
    return {
        str(field.get("path"))
        for handle in (manifest.get("connections") or {}).get("outputs", [])
        for field in (handle.get("output_schema") or [])
    }


def _manifests() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(NODES.glob("*/*/node-manifest.json"))
    ]


def _versions(manifests: list[dict]) -> dict[str, list[tuple[str, set[str]]]]:
    """node_id (as DECLARED, not the folder) -> [(version, declared output paths)], sorted."""
    by_node: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
    for manifest in manifests:
        by_node[str(manifest["node_id"])].append(
            (str(manifest["version"]), _output_paths(manifest))
        )
    for versions in by_node.values():
        versions.sort(key=lambda item: _semver(item[0]))
    return by_node


def _pairs(manifests: list[dict]) -> list[tuple[str, str, set[str], str, set[str]]]:
    out = []
    for node_id, versions in sorted(_versions(manifests).items()):
        for (prev_v, prev_p), (cur_v, cur_p) in pairwise(versions):
            if _semver(prev_v)[0] == _semver(cur_v)[0]:
                out.append((node_id, prev_v, prev_p, cur_v, cur_p))
    return out


_MANIFESTS = _manifests()
#: Empty while every node ships a single version; populated as soon as a node ships a
#: second version in the same major, with no change to this file.
_PAIRS = _pairs(_MANIFESTS)


def test_the_scan_found_manifests_with_outputs() -> None:
    """Guard the guard: a broken glob or a renamed key would make the check vacuous.

    The pair count is not a useful floor (it is zero when every node ships one version),
    so the scan itself is checked: it must find the node manifests and read declared
    output paths out of them.
    """
    assert len(_MANIFESTS) >= 100, f"only {len(_MANIFESTS)} node manifests found — glob broken?"
    declaring = [m for m in _MANIFESTS if _output_paths(m)]
    assert len(declaring) >= 50, (
        f"only {len(declaring)} manifests declare an output path — is "
        "`connections.outputs[].output_schema[].path` still the shape?"
    )


def test_a_second_version_in_the_major_is_paired_and_a_dropped_output_is_seen() -> None:
    """The pairing works on the real manifests, proven by adding a synthetic successor.

    A shipped manifest that declares outputs gets an in-memory successor in the same
    major that drops one path, plus one in the next major; only the same-major one pairs.
    """
    base = next(m for m in _MANIFESTS if _output_paths(m))
    major, minor, _patch = _semver(str(base["version"]))
    successor = json.loads(json.dumps(base))
    successor["version"] = f"{major}.{minor + 1}.0"
    outputs = successor["connections"]["outputs"]
    dropped = next(h for h in outputs if h.get("output_schema"))["output_schema"].pop()
    next_major = json.loads(json.dumps(successor))
    next_major["version"] = f"{major + 1}.0.0"

    pairs = [p for p in _pairs([*_MANIFESTS, successor, next_major]) if p[0] == base["node_id"]]

    assert [(a, b) for _n, a, _pa, b, _pb in pairs] == [
        (str(base["version"]), successor["version"])
    ]
    (_n, _a, prev_paths, _b, paths) = pairs[0]
    assert prev_paths - paths == {str(dropped["path"])}


def test_a_minor_does_not_drop_a_declared_output() -> None:
    """Looped, not parametrized: ``_PAIRS`` is legitimately empty while every node ships one
    version, and an empty parameter set made pytest skip this test."""
    failures = []
    for node_id, prev_version, prev_paths, version, paths in _PAIRS:
        if (node_id, prev_version, version) in EXEMPTIONS:
            continue
        dropped = sorted(prev_paths - paths)
        if dropped:
            failures.append(
                f"{node_id}@{version} declares {len(paths)} output path(s) where "
                f"{prev_version} declared {len(prev_paths)}; it drops {dropped}."
            )
    assert not failures, (
        "\n".join(failures)
        + "\nWithin a major an output may only be added. If the new version forgot its "
        "output_schema, G15 is now skipping every shipped reference into it and still "
        "reporting green — declare it from the handler's real return. If a predecessor "
        "path was a ghost, remove it from the predecessor too."
    )


def test_the_exemptions_are_still_accurate() -> None:
    pairs = {(n, a, b): (pa, pb) for n, a, pa, b, pb in _PAIRS}
    for key, reason in sorted(EXEMPTIONS.items()):
        assert reason.strip(), f"{key} is exempt with no reason"
        assert key in pairs, f"{key} is exempt but is no longer a same-major version pair"
        prev_paths, paths = pairs[key]
        assert prev_paths - paths, f"{key} no longer drops anything — remove the exemption"
