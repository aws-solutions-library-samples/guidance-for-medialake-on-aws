"""As-ran node version pinning at pipeline save.

Only the canvas sends a node version, so every programmatic author (agents,
templates, direct API) previously persisted ``version: null`` — leaving the
deployed definition unpinned and dead-ending the canvas' node-settings dialog,
which requires a version. Pinning happens from the SAME catalog answer the
graph is validated against.
"""

from __future__ import annotations

from domain.models import ExecutionPattern, NodeCategory, NodeConfig

from pipelines.api.routes._catalog import pin_node_versions


def _node(instance_id: str, node_type: str, version: str | None = None) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        version=version,
    )


class TestPinNodeVersions:
    def test_fills_an_unpinned_version_from_the_catalog(self):
        nodes = [_node("n1", "map-items")]
        pin_node_versions(nodes, {"map-items": {"version": "1.0.0"}})
        assert nodes[0].version == "1.0.0"

    def test_never_overrides_an_explicit_version(self):
        nodes = [_node("n1", "map-items", version="0.9.0")]
        pin_node_versions(nodes, {"map-items": {"version": "1.0.0"}})
        assert nodes[0].version == "0.9.0"

    def test_accepts_the_latest_version_spelling(self):
        nodes = [_node("n1", "delay")]
        pin_node_versions(nodes, {"delay": {"latest_version": "1.2.0"}})
        assert nodes[0].version == "1.2.0"

    def test_prefers_the_resolved_version_over_latest(self):
        """The resolved definition IS the validated one — prefer its version."""
        nodes = [_node("n1", "delay")]
        pin_node_versions(nodes, {"delay": {"version": "1.0.0", "latest_version": "2.0.0"}})
        assert nodes[0].version == "1.0.0"

    def test_leaves_version_empty_when_the_catalog_says_nothing(self):
        """An unknown/unversioned type stays unpinned — validation, not this
        helper, decides whether that graph is acceptable."""
        nodes = [_node("n1", "mystery-node")]
        pin_node_versions(nodes, {})
        assert not nodes[0].version

    def test_pins_each_node_independently(self):
        nodes = [
            _node("n1", "map-items"),
            _node("n2", "delay", version="9.9.9"),
            _node("n3", "generate-items"),
        ]
        pin_node_versions(
            nodes,
            {
                "map-items": {"version": "1.0.0"},
                "delay": {"version": "1.0.0"},
                "generate-items": {"version": "1.1.0"},
            },
        )
        assert [n.version for n in nodes] == ["1.0.0", "9.9.9", "1.1.0"]
