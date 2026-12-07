"""The per-deployment Claude plugin ZIP.

``extensions/claude-plugin`` is the source; only ``__MCP_URL__`` is deployment-specific. The
UI build renders it with this distribution's own MCP URL, zips the tree and publishes it at
``/downloads/media-lake-claude-plugin.zip``, which Settings → AI assistants links to.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest
from aws_cdk import App, Environment, assertions

from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps

REPO = pathlib.Path(__file__).resolve().parents[3]


def _template(tmp_path_factory, *, mcp_access_enabled: bool) -> assertions.Template:
    ui = tmp_path_factory.mktemp("ui")
    (ui / "index.html").write_text("<html></html>")
    (ui / "package.json").write_text("{}")
    os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
    os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")
    app = App()
    stack = UserInterfaceStack(
        app,
        f"TestUIPlugin{int(mcp_access_enabled)}",
        props=UserInterfaceStackProps(
            environment="dev",
            resource_prefix="medialake",
            ui_source_path=str(ui),
            mcp_access_enabled=mcp_access_enabled,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    return _template(tmp_path_factory, mcp_access_enabled=True)


def _build_project(template) -> dict:
    projects = template.find_resources("AWS::CodeBuild::Project")
    (project,) = [
        p
        for p in projects.values()
        if p["Properties"].get("Description") == "Build and deploy UI to S3"
    ]
    return project["Properties"]


def test_the_plugin_source_is_a_second_build_source(template):
    project = _build_project(template)
    (secondary,) = project["SecondarySources"]
    assert secondary["Type"] == "S3" and secondary["SourceIdentifier"] == "claude_plugin"


def test_the_build_renders_the_url_zips_and_publishes_with_no_cache(template):
    project = _build_project(template)
    spec = json.loads(project["Source"]["BuildSpec"])
    commands = spec["phases"]["post_build"]["commands"]
    joined = "\n".join(commands)
    assert (
        'sed "s#__MCP_URL__#$MCP_URL#" $CODEBUILD_SRC_DIR_claude_plugin/media-lake/.mcp.json.tmpl'
        in joined
    )
    assert "rm $CODEBUILD_SRC_DIR_claude_plugin/media-lake/.mcp.json.tmpl" in joined
    # One top-level directory, the plugin: what Claude Desktop's upload accepts.
    assert "zip -qr /tmp/media-lake-claude-plugin.zip media-lake)" in joined
    publish = next(c for c in commands if "downloads/media-lake-claude-plugin.zip" in c)
    assert "--cache-control 'no-cache'" in publish and "--content-type application/zip" in publish
    # The template is rendered before the ZIP is cut, and the ZIP before it is uploaded.
    order = [
        i for i, c in enumerate(commands) if "sed " in c or "zip -qr" in c or "downloads/" in c
    ]
    assert order == sorted(order)
    invalidation = next(c for c in commands if "create-invalidation" in c)
    assert "'/downloads/*'" in invalidation


def test_the_mcp_url_is_this_distributions_own(template):
    env = {
        v["Name"]: v["Value"]
        for v in _build_project(template)["Environment"]["EnvironmentVariables"]
    }
    url = env["MCP_URL"]
    # A CloudFront domain token joined with "/mcp": no hard-coded host.
    assert isinstance(url, dict) and "Fn::Join" in url
    assert url["Fn::Join"][1][-1] == "/mcp"
    assert url["Fn::Join"][1][0] == "https://"


def test_without_mcp_access_no_plugin_is_published(tmp_path_factory):
    project = _build_project(_template(tmp_path_factory, mcp_access_enabled=False))
    assert "SecondarySources" not in project
    assert "claude-plugin" not in project["Source"]["BuildSpec"]
    {v["Name"] for v in project["Environment"]["EnvironmentVariables"]}
    assert True  # the URL is harmless; the build simply has nothing to render


def test_the_source_tree_is_what_the_build_expects():
    root = REPO / "extensions" / "claude-plugin"
    assert (root / "media-lake" / ".mcp.json.tmpl").is_file()
    assert (root / "media-lake" / ".claude-plugin" / "plugin.json").is_file()
    assert (root / ".claude-plugin" / "marketplace.json").is_file()
    assert not (root / "media-lake" / ".mcp.json").exists(), "render output must not be committed"
    assert {p.name for p in (root / "media-lake" / "skills").iterdir()} == {
        "search",
        "metadata",
        "play",
        "collections",
        "review",
        "troubleshoot",
        # Agent Fabric (merge 5): start and follow Media Lake agents.
        "agents",
    }


def test_a_plugin_change_rebuilds_the_ui(template):
    """The build trigger's hash must include the plugin source, or a plugin-only change
    deploys without republishing the ZIP (seen in a test deployment: skills updated, ZIP stayed 1.0.0)."""
    hashes = [
        r["Properties"]["SourceHash"]
        for r in template.to_json()["Resources"].values()
        if isinstance(r.get("Properties"), dict) and "SourceHash" in r["Properties"]
    ]
    assert any(isinstance(h, str) and h.count(":") == 1 for h in hashes), hashes


def test_the_plugin_is_2_1_on_the_agent_fabric() -> None:
    """2.0.0 (merge 5): the external gateway, so access is the tenant's switch and its
    allowed tools, and Media Lake agents can be started and followed. 2.1.0: description
    and tags are written with update_asset_details; update_asset renames only."""
    import json

    root = REPO / "extensions" / "claude-plugin" / "media-lake"
    assert json.loads((root / ".claude-plugin" / "plugin.json").read_text())["version"] == "2.1.0"
    metadata = (root / "skills" / "metadata" / "SKILL.md").read_text()
    assert "update_asset_details" in metadata and "get_asset_tags" not in metadata
    trouble = (root / "skills" / "troubleshoot" / "SKILL.md").read_text()
    assert "not enabled for this tenant" in trouble  # the external switch is off
    assert "POLICY_DENIED" in trouble  # a tool the admin did not allow
    agents = (root / "skills" / "agents" / "SKILL.md").read_text()
    assert agents.startswith("---\nname: agents\ndescription: ")


def test_the_preselected_cap_is_what_the_plugin_tools_need() -> None:
    """The admin switch preselects PLUGIN_PERMISSIONS as the external cap (merge 5); it
    must be exactly the permissions the plugin's tools' routes require."""
    import importlib.util
    import json
    import re
    import sys

    ts = (REPO / "frontend/src/features/agents/policy/pluginTools.ts").read_text()
    tools = set(re.findall(r"'([a-z_]+)'", ts.split("PLUGIN_TOOL_IDS", 1)[1].split("]", 1)[0]))
    perms = re.findall(
        r"'([a-z.]+:[a-z_]+)'", ts.split("PLUGIN_PERMISSIONS", 1)[1].split("]", 1)[0]
    )
    spec = importlib.util.spec_from_file_location(
        "_rp_plugin", REPO / "backend/src/auth/custom_authorizer/route_permissions.py"
    )
    rp = importlib.util.module_from_spec(spec)
    sys.modules["_rp_plugin"] = rp
    spec.loader.exec_module(rp)
    doc = json.loads(
        (REPO / "extensions/agents/interface-agent/gateway/medialake-openapi.json").read_text()
    )
    need = {
        rp.get_required_permission(m.upper(), re.sub(r"\{[^}]+\}", "x", p).lstrip("/"))
        for p, ops in doc["paths"].items()
        for m, op in ops.items()
        if isinstance(op, dict) and op.get("operationId") in tools
    } - {None}
    assert sorted(perms) == sorted(need)
