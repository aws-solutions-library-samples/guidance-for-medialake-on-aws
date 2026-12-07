"""Node version ranges are resolved against the catalog at save and pinned (R8).

Exercises the real ``_catalog.resolve_node_version_ranges`` with a fake catalog
client, bypassing the permissive autouse stub.

"""

from __future__ import annotations

import pytest
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.models import ExecutionPattern, NodeCategory, NodeConfig


def _node(
    instance_id: str,
    node_type: str,
    *,
    version: str | None = None,
    version_range: str | None = None,
):
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        version=version,
        version_range=version_range,
    )


class _FakeCatalog:
    def __init__(self, versions: dict[str, list[str]]):
        self._versions = versions

    def list_versions(self, node_id: str) -> list[str]:
        from infra.catalog_client import NodeNotFoundError

        if node_id not in self._versions:
            raise NodeNotFoundError(node_id)
        return list(self._versions[node_id])


pytestmark = pytest.mark.real_catalog  # opt out of the permissive autouse stub


@pytest.fixture
def resolve(monkeypatch):
    from infra import catalog_client as cc

    from pipelines.api.routes._catalog import resolve_node_version_ranges

    def _run(nodes, versions, **kwargs):
        monkeypatch.setattr(cc, "get_catalog_client", lambda: _FakeCatalog(versions))
        return resolve_node_version_ranges(nodes, **kwargs)

    return _run


class TestResolutionAtSave:
    def test_template_range_resolves_to_the_highest_patch_and_is_recorded(self, resolve):
        nodes = [
            _node("n1", "s3-copy", version_range="~1.2.0"),
            _node("n2", "s3-copy", version_range="~1.2.0"),
        ]
        resolved = resolve(nodes, {"s3-copy": ["1.1.0", "1.2.0", "1.2.5", "1.3.0"]})
        assert resolved == {"s3-copy": "1.2.5"}
        assert [n.version for n in nodes] == ["1.2.5", "1.2.5"]
        assert [n.version_range for n in nodes] == ["~1.2.0", "~1.2.0"]

    def test_hand_placed_node_with_a_pin_gets_a_patch_range_by_default(self, resolve):
        nodes = [_node("n1", "delay", version="1.0.0")]
        resolve(nodes, {"delay": ["1.0.0", "1.0.2"]})
        assert nodes[0].version_range == "~1.0.0"
        assert nodes[0].version == "1.0.2"  # takes the patch (default)

    def test_node_with_neither_pin_nor_range_is_left_for_pin_node_versions(self, resolve):
        nodes = [_node("n1", "delay")]
        assert resolve(nodes, {"delay": ["1.0.0"]}) == {}
        assert nodes[0].version is None

    def test_unsatisfiable_range_is_a_400_naming_type_range_and_available(self, resolve):
        nodes = [_node("n1", "s3-copy", version_range="~2.0.0")]
        with pytest.raises(BadRequestError) as excinfo:
            resolve(nodes, {"s3-copy": ["1.2.0", "1.3.0"]})
        msg = str(excinfo.value)
        assert (
            "PIPE_NODE_RANGE_UNRESOLVABLE" in msg
            and "s3-copy" in msg
            and "~2.0.0" in msg
            and "1.3.0" in msg
        )

    def test_mixed_ranges_for_one_type_are_a_400(self, resolve):
        nodes = [
            _node("n1", "s3-copy", version_range="~1.1.0"),
            _node("n2", "s3-copy", version_range="~1.2.0"),
        ]
        with pytest.raises(BadRequestError, match="PIPE_NODE_RANGE_MIXED"):
            resolve(nodes, {"s3-copy": ["1.2.0"]})

    def test_unreadable_range_is_a_named_client_error(self, resolve):
        nodes = [_node("n1", "s3-copy", version_range="latest")]
        with pytest.raises(BadRequestError, match="PIPE_NODE_RANGE_INVALID.*'s3-copy'"):
            resolve(nodes, {"s3-copy": ["1.2.0"]})

    def test_unreadable_version_is_a_named_client_error(self, resolve):
        nodes = [_node("n1", "s3-copy", version="v1")]
        with pytest.raises(BadRequestError, match="PIPE_NODE_RANGE_INVALID.*'s3-copy'"):
            resolve(nodes, {"s3-copy": ["1.2.0"]})

    def test_update_keeps_a_pin_the_catalog_has_since_deprecated(self, resolve):
        """The catalog lists only non-deprecated versions; an edit of a pipeline pinned
        to a now-deprecated 1.2.5 must still save (retain_pins), while a create must not."""
        nodes = [_node("n1", "s3-copy", version="1.2.5", version_range="~1.2.0")]
        assert resolve(nodes, {"s3-copy": ["1.2.0"]}, retain_pins=True) == {"s3-copy": "1.2.5"}
        nodes = [_node("n1", "s3-copy", version="1.2.5", version_range="~1.2.0")]
        assert resolve(nodes, {"s3-copy": ["1.2.0"]}) == {"s3-copy": "1.2.0"}

    def test_unknown_node_type_is_unresolvable_not_a_crash(self, resolve):
        nodes = [_node("n1", "ghost", version_range="~1.0.0")]
        with pytest.raises(BadRequestError, match="PIPE_NODE_RANGE_UNRESOLVABLE"):
            resolve(nodes, {})
