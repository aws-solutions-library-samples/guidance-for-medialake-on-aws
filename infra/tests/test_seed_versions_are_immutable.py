"""A seeded version's content never changes under the same version.

Found during development: adding the two delegation operations to the medialake-api
spec changed the interface agent's direct tools, so version 2.0.0's content
changed while its version stayed 2.0.0. The PlatformSeeder refused it on the
deploy and the agents stack rolled back. This test catches it before a deploy:
every version the bundle builds must match the digest recorded for it in
versions.lock.json, and a new version must be recorded there.
"""

from __future__ import annotations

import json
from pathlib import Path

from custom_resources.platform_seeder import bundle

_LOCK = Path(bundle.BUNDLE_DIR) / "versions.lock.json"


def test_the_interface_agent_version_matches_its_recorded_digest():
    built = bundle.build_bundle()["interfaceAgent"]["version"]
    recorded = json.loads(_LOCK.read_text())["interfaceAgent"]
    assert built["version"] in recorded, (
        f"interface agent {built['version']} is not in versions.lock.json; record its digest"
    )
    assert recorded[built["version"]] == built["digest"], (
        f"interface agent {built['version']} changed content; give it a new version"
    )


def test_each_specialist_version_matches_its_recorded_digest():
    built = bundle.build_bundle()["specialists"]
    assert [s["key"] for s in built] == ["langgraph-specialist"]
    recorded = json.loads(_LOCK.read_text())["specialists"]
    for s in built:
        v = s["version"]
        assert recorded[s["key"]].get(v["version"]) == v["digest"], (
            f"{s['key']} {v['version']} is new or changed; record it or give it a new version"
        )


def test_the_langgraph_specialist_is_a_portable_task_agent():
    (s,) = bundle.build_bundle()["specialists"]
    assert s["capabilities"] == ["text.summarise"]
    assert s["runtimeProfile"] == "langgraph-task"
    assert s["agentIdEnv"] == "LANGGRAPH_AGENT_ID"
    v = s["version"]
    assert v["version"] == "1.0.0"
    assert v["skillRefs"] == [] and v["directToolIds"] == []
    assert v["limits"]["maxDelegationDepth"] == 0
    assert v["instructions"].strip()
