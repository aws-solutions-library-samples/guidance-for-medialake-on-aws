"""The source-reading check for the change that lands the agents API tree.

The sources and the synthesized agents stack
hold the change's end state, and none of the replaced seams comes back. It
reads files and the template only; it imports no service code.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from tests._consumer_routes import consumer_template

from ..stacks.test_agents_service_hardening import template as _stack_template

REPO = Path(__file__).resolve().parents[3]
ROUTES = REPO / "backend" / "src" / "agents" / "api" / "routes"
NODE_HANDLERS = sorted((REPO / "extensions" / "nodes" / "agent-task").glob("*/src/handler.py"))
RUNTIME = REPO / "extensions" / "agents" / "interface-agent"
FRONTEND = REPO / "frontend" / "src"
CUSTOM_RESOURCES = REPO / "infra" / "custom_resources"
TASK_CALLBACK = REPO / "backend" / "src" / "agents" / "workers" / "task_callback"


@pytest.fixture(scope="module")
def resources() -> dict:
    return consumer_template(_stack_template.__wrapped__()).to_json()["Resources"]


def _py(root: Path):
    for path in root.rglob("*.py"):
        if "__pycache__" not in path.parts and "tests" not in path.parts:
            yield path


def _routes() -> dict[tuple[str, str], ast.FunctionDef]:
    found = {}
    for source in ROUTES.glob("*.py"):
        for fn in ast.parse(source.read_text()).body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for dec in fn.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                ):
                    found[(dec.func.attr.upper(), dec.args[0].value)] = fn
    return found


def _frontend_sources():
    for path in FRONTEND.rglob("*.ts*"):
        name = path.name
        if "__tests__" in path.parts or ".test." in name or ".stories." in name:
            continue
        yield path


# ----------------------------------------------------------------- must hold


def test_the_task_start_is_served_by_the_proxy_through_the_custom_authorizer(resources):
    """Decided 2026-11-12: no explicit ``/agents/tasks`` resource (it broke the upgrade
    of environments with ``/agents/{proxy+}``). ``POST /agents/tasks`` reaches the
    proxy's CUSTOM POST, where the authorizer requires ``agents.tasks:create``."""
    tree = {
        k: r["Properties"]["PathPart"]
        for k, r in resources.items()
        if r["Type"] == "AWS::ApiGateway::Resource"
    }
    assert "tasks" not in tree.values()
    (proxy_id,) = [k for k, part in tree.items() if part == "{proxy+}"]
    methods = [
        r["Properties"]
        for r in resources.values()
        if r["Type"] == "AWS::ApiGateway::Method"
        and r["Properties"].get("ResourceId") == {"Ref": proxy_id}
        and r["Properties"]["HttpMethod"] == "POST"
    ]
    assert [m["AuthorizationType"] for m in methods] == ["CUSTOM"]


def test_the_task_handler_parses_c8_and_needs_no_service_principal():
    fn = _routes()[("POST", "/agents/tasks")]
    source = ast.unparse(fn)
    assert re.search(r"parse_request_body\(app, TaskRunRequest\w*\)", source)
    assert "require_service_principal" not in source


def test_the_run_core_routes_exist():
    routes = _routes()
    for key in (
        ("POST", "/agents/runs"),
        ("GET", "/agents/runs"),
        ("GET", "/agents/sessions/<session_id>/messages"),
        ("POST", "/agents/<agent_id>/versions"),
    ):
        assert key in routes, key


def test_every_agent_task_version_makes_the_c8_call():
    assert NODE_HANDLERS
    for handler in NODE_HANDLERS:
        source = handler.read_text()
        assert "/agents/tasks" in source, handler
        assert "def invoke_runtime" in source, handler


def test_one_task_callback_rule_matches_agent_task_completed(resources):
    rules = [
        r["Properties"]
        for r in resources.values()
        if r["Type"] == "AWS::Events::Rule"
        and "TaskCallback" in json.dumps(r["Properties"].get("Targets", []))
    ]
    assert len(rules) == 1
    assert rules[0]["EventPattern"] == {
        "source": ["media-lake.agents"],
        "detail-type": ["AgentTaskCompleted"],
    }


def test_one_platform_seed_with_exactly_its_c10_properties(resources):
    seeds = [r for r in resources.values() if r["Type"] == "Custom::AgentFabricSeed"]
    assert len(seeds) == 1
    props = set(seeds[0]["Properties"]) - {"ServiceToken"}
    assert props == {"ResourcePrefix", "Environment", "SeedDigest", "SeedBundleS3Uri"}


# ----------------------------------------------------------------- must not come back


def test_no_agent_task_version_calls_prepare_task():
    for handler in NODE_HANDLERS:
        assert "_call_prepare_task" not in handler.read_text(), handler


def test_the_replaced_routes_are_gone():
    for method, path in _routes():
        assert not path.startswith("/agents/tasks/"), path
        assert not re.fullmatch(r"/agents/<\w+>/(actions|invoke|cost-facts)", path), path
        assert not path.endswith("/history"), path
        assert "completion" not in path, path


def test_the_runtime_posts_no_removed_seam():
    for path in _py(RUNTIME):
        source = path.read_text()
        assert not re.search(
            r"tasks/[^\"']*/completion|invocations/[^\"']*/completion|cost-facts", source
        ), path
        assert "revisions/" not in source, path


def test_the_frontend_builds_no_removed_path_and_reads_no_agent_type():
    removed = re.compile(
        r"agents/sessions/\$\{[^}]+\}/history|agents/\$\{[^}]+\}/(actions|invoke)\b"
    )
    for path in _frontend_sources():
        source = path.read_text()
        assert not removed.search(source), path
        assert "agentType" not in source, path


def test_no_frontend_agent_or_skill_write_takes_instructions():
    # The body creates (POST agents, POST agents/skills) and the agent patch
    # carry no instructions; a version publish does.
    write = re.compile(
        r"api\.(post|patch)<[^>]*>\(\s*(['`])(agents|agents/skills|agents/\$\{[^}`]+\})\2"
    )
    for path in _frontend_sources():
        source = path.read_text()
        for match in write.finditer(source):
            start = source.rfind("export async function", 0, match.start())
            signature = source[start : source.find("{", source.find(")", start))]
            assert "instructions" not in signature, (path, signature[:120])


def test_the_removed_resources_and_the_old_seeder_are_not_synthesized(resources):
    parts = {
        r["Properties"]["PathPart"]
        for r in resources.values()
        if r["Type"] == "AWS::ApiGateway::Resource"
    }
    assert "history" not in parts
    assert "actions" not in parts
    assert not any("SeedInterfaceAgent" in k for k in resources)


def test_no_custom_resource_compiles_or_writes_agent_instructions():
    for path in _py(CUSTOM_RESOURCES):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = ast.unparse(node.func)
                assert not callee.endswith(("_deploy_agent", "_compile_revision_artifact")), path
                # An agent body carries no instructions; a published version does
                # (AgentVersion, the seeded version), so a version
                # constructor is the one place they belong.
                if "Agent" in callee and "Version" not in callee:
                    assert all(kw.arg != "instructions" for kw in node.keywords), (path, callee)
            if isinstance(node, (ast.Assign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    assert not (
                        isinstance(target, ast.Attribute) and target.attr == "instructions"
                    ), path


def test_the_task_callback_reads_no_task_registration():
    for path in _py(TASK_CALLBACK):
        source = path.read_text()
        assert "TASK_REG#" not in source, path
        assert not re.search(r"\w*task_registration\w*\(", source), path


def test_nothing_matches_or_names_agent_execution_completed(resources):
    for r in resources.values():
        if r["Type"] == "AWS::Events::Rule":
            assert "AgentExecutionCompleted" not in json.dumps(r["Properties"].get("EventPattern"))
    for root in (
        REPO / "backend" / "src" / "agents",
        REPO / "extensions" / "agents",
        REPO / "extensions" / "nodes" / "agent-task",
        REPO / "infra" / "constants",
    ):
        for path in _py(root):
            assert "AgentExecutionCompleted" not in path.read_text(), path


def test_no_agents_code_filters_on_a_published_revision():
    for path in _py(REPO / "backend" / "src" / "agents"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "published_revision_id":
                pytest.fail(f"{path}: reads published_revision_id")
            if isinstance(node, ast.Constant) and node.value == "published_revision_id":
                pytest.fail(f"{path}: names published_revision_id")
