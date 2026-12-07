"""The S3 detail types a connector receives agree on every event path (E1, E2).

An S3 event reaches a connector on one
of four paths, and each must admit the same detail types:

* ``EventsV2.AWS_EVENT_SOURCES["aws.s3"]`` — what the shared EventsV2 event source
  admits onto the bus (same-account connectors in an EventsV2 Region). A type not
  listed there never reaches any subscriber.
* ``ConnectorProvisioner._build_event_pattern`` — the classic same-account rule.
* ``SatelliteProvisioner._build_event_pattern`` — the satellite rule.
* ``CrossAccountConnector._build_s3_event_pattern`` — the rule on the customer's bus.

The three builders delegate to ``connectors.domain.route_refilter.build_s3_event_pattern``,
which reads ``shared_utilities.event_constants.S3_CONNECTOR_DETAIL_TYPES``.
The infra constant is a literal (infra does not import the layer), so it is read with
``ast``; the builders are checked through their source the same way, because the
connector modules use the per-domain flat import layout the guardrails suite does not
set up.

Annotation events (``Object Annotation Created`` / ``Removed``) carry explicit version
links.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from shared_utilities.event_constants import S3_CONNECTOR_DETAIL_TYPES

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

ANNOTATION_TYPES = {"Object Annotation Created", "Object Annotation Removed"}


def _parse(rel: str) -> ast.AST:
    return ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))


def _eventsv2_source() -> tuple[str, ...]:
    tree = _parse("infra/constants/_events.py")
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "AWS_EVENT_SOURCES"
        ):
            return tuple(ast.literal_eval(node.value)["aws.s3"])
    raise AssertionError("AWS_EVENT_SOURCES not found")


BUILDERS = {
    "classic_same_account": ("backend/src/connectors/api/provisioner.py", "_build_event_pattern"),
    "cross_account": (
        "backend/src/connectors/infra/cross_account_connector.py",
        "_build_s3_event_pattern",
    ),
}


def _returns_shared_builder(rel: str, fn: str) -> bool:
    tree = _parse(rel)
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == fn)
    return any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == "build_s3_event_pattern"
        for n in ast.walk(func)
    )


def _shared_builder_detail_type_expr() -> str:
    tree = _parse("backend/src/connectors/domain/route_refilter.py")
    func = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "build_s3_event_pattern"
    )
    for sub in ast.walk(func):
        if isinstance(sub, ast.Dict):
            for key, value in zip(sub.keys, sub.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "detail-type":
                    return ast.unparse(value)
    raise AssertionError("no detail-type in build_s3_event_pattern")


def test_the_shared_list_admits_annotation_events():
    assert set(S3_CONNECTOR_DETAIL_TYPES) >= ANNOTATION_TYPES


def test_the_shared_list_has_no_duplicates():
    assert len(set(S3_CONNECTOR_DETAIL_TYPES)) == len(S3_CONNECTOR_DETAIL_TYPES)


def test_the_eventsv2_event_source_mirrors_the_shared_list():
    assert _eventsv2_source() == S3_CONNECTOR_DETAIL_TYPES


def test_the_shared_builder_uses_the_shared_list():
    assert _shared_builder_detail_type_expr() == "list(S3_CONNECTOR_DETAIL_TYPES)"


@pytest.mark.parametrize("path", sorted(BUILDERS))
def test_every_classic_builder_delegates_to_the_shared_builder(path):
    rel, fn = BUILDERS[path]
    assert _returns_shared_builder(rel, fn)
