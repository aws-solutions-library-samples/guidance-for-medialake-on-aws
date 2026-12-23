"""The platform seed bundle says usable things and matches the gateway.

The bundle replaces the old seeder's ``INTERFACE_INSTRUCTIONS``, ``SKILLS`` and
``TOOL_CATALOG`` constants. The checks those constants carried move here:

* the interface agent's instructions are its whole system prompt, so canvas
  authoring has to be in them;
* skill instructions reach the prompt, so every tool they name has to be a real
  gateway tool;
* every gateway tool route needs a capability on the fail-closed
  ``SERVICE#agents-runtime`` identity, or it is a silent 403 at the edge.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SEEDER_DIR = REPO_ROOT / "infra" / "custom_resources" / "platform_seeder"
GATEWAY_SPEC = (
    REPO_ROOT / "extensions" / "agents" / "interface-agent" / "gateway" / "medialake-openapi.json"
)
ROUTE_PERMISSIONS_MODULE = (
    REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _resolver(region: str, geography: str | None = None):
    """The resolver AgentsService passes for ``region``."""
    from constants import BedrockModels

    def resolve(model_id: str) -> str | None:
        try:
            return BedrockModels.inference_id(model_id, region, geography)
        except ValueError:
            return None

    return resolve


@pytest.fixture(scope="module")
def bundle_module():
    return _load("_platform_seed_bundle", SEEDER_DIR / "bundle.py")


@pytest.fixture(scope="module")
def bundle(bundle_module) -> dict:
    return bundle_module.build_bundle()


@pytest.fixture(scope="module")
def instructions(bundle) -> str:
    return bundle["interfaceAgent"]["version"]["instructions"]


@pytest.fixture(scope="module")
def skills(bundle) -> dict[str, dict]:
    return {s["skillId"]: s for s in bundle["skills"]}


@pytest.fixture(scope="module")
def gateway_operations() -> list[tuple[str, str, str]]:
    spec = json.loads(GATEWAY_SPEC.read_text(encoding="utf-8"))
    return [
        (op["operationId"], method.upper(), path)
        for path, methods in spec["paths"].items()
        for method, op in methods.items()
        if method in {"get", "post", "put", "patch", "delete"} and "operationId" in op
    ]


@pytest.fixture(scope="module")
def required_permission():
    """The authorizer's own resolver, so wildcard precedence is production's."""
    return _load("_route_permissions_under_test", ROUTE_PERMISSIONS_MODULE).get_required_permission


class TestTheBundleIsDeterministic:
    def test_same_sources_same_digest(self, bundle_module) -> None:
        assert bundle_module.bundle_digest() == bundle_module.bundle_digest()

    def test_digest_covers_the_content(self, bundle_module, bundle) -> None:
        changed = json.loads(json.dumps(bundle))
        changed["interfaceAgent"]["version"]["instructions"] += " "
        assert bundle_module.bundle_digest(bundle_module.bundle_bytes(changed)) != (
            bundle_module.bundle_digest()
        )


class TestTheInterfaceAgentVersion:
    def test_c10_model_rule_and_user_tools(self, bundle) -> None:
        version = bundle["interfaceAgent"]["version"]
        assert version["supportedModels"] == {"rule": "all-active-chat-profiles"}
        assert version["acceptsUserSuppliedTools"] is True

    @pytest.mark.parametrize(
        ("region", "expected"),
        [
            ("us-east-1", "us.anthropic.claude-sonnet-5-5"),
            ("eu-west-1", "eu.anthropic.claude-sonnet-5-5"),
        ],
    )
    def test_its_default_model_is_sonnet_5_5_for_the_region(
        self, bundle_module, region: str, expected: str
    ) -> None:
        built = bundle_module.build_bundle(resolve_model_id=_resolver(region))
        version = built["interfaceAgent"]["version"]
        default = next(
            p
            for p in built["modelProfiles"]
            if p["modelProfileId"] == version["defaultModelProfileId"]
        )
        assert default["providerModelId"] == expected
        prefix = expected.split(".", 1)[0]
        assert all(p["providerModelId"].startswith(f"{prefix}.") for p in built["modelProfiles"])

    def test_a_model_without_a_profile_in_the_geography_is_dropped(self, bundle_module) -> None:
        """Pinned to ca., Sonnet 5 and Opus 5.5 (no ca. profile) are left out."""
        dropped: list[str] = []
        built = bundle_module.build_bundle(
            resolve_model_id=_resolver("ca-central-1", "ca"), dropped=dropped
        )
        assert {p["modelProfileId"]: p["providerModelId"] for p in built["modelProfiles"]} == {
            "sonnet-5-5": "ca.anthropic.claude-sonnet-5-5",
            "haiku-5-5": "ca.anthropic.claude-haiku-5-5",
        }
        assert built["modelProfiles"][0]["fallbackProviderModelIds"] == []
        assert sorted(dropped) == [
            "anthropic.claude-opus-5-5",
            "anthropic.claude-sonnet-5",
            "anthropic.claude-sonnet-5",
        ]

    def test_the_default_profile_fails_closed(self, bundle_module) -> None:
        """Tokyo has no Sonnet 5.5 geographic profile, and global. is opt-in."""
        with pytest.raises(ValueError, match="default model profile is not seeded"):
            bundle_module.build_bundle(resolve_model_id=_resolver("ap-northeast-1"))
        built = bundle_module.build_bundle(resolve_model_id=_resolver("ap-northeast-1", "global"))
        assert built["modelProfiles"][0]["providerModelId"] == "global.anthropic.claude-sonnet-5-5"

    def test_the_default_claude_model_sets_the_seeded_default(self, bundle_module) -> None:
        """haiku in Tokyo seeds Haiku 5.5 (jp.) as both agents' default, so it builds."""
        built = bundle_module.build_bundle(
            resolve_model_id=_resolver("ap-northeast-1"),
            default_model_id="anthropic.claude-haiku-5-5",
        )
        agent = built["interfaceAgent"]["version"]
        (specialist,) = [s["version"] for s in built["specialists"]]
        for v in (agent, specialist):
            assert v["defaultModelProfileId"] == "haiku-5-5"
        assert agent["version"].endswith("+haiku-5-5")
        assert specialist["version"] == "1.0.0+haiku-5-5"
        profiles = {p["modelProfileId"]: p["providerModelId"] for p in built["modelProfiles"]}
        assert profiles["haiku-5-5"] == "jp.anthropic.claude-haiku-5-5"

    def test_the_standard_default_keeps_the_published_versions(self, bundle_module, bundle) -> None:
        """sonnet-5.5 is the manifest default, so the locked versions are unchanged."""
        built = bundle_module.build_bundle(default_model_id="anthropic.claude-sonnet-5-5")
        assert built["interfaceAgent"] == bundle["interfaceAgent"]
        assert built["specialists"] == bundle["specialists"]

    def test_a_default_model_with_no_seeded_profile_is_refused(self, bundle_module) -> None:
        with pytest.raises(ValueError, match="no seeded model profile"):
            bundle_module.build_bundle(default_model_id="anthropic.claude-sonnet-4-6")

    def test_sonnet_4_6_is_not_seeded(self, bundle) -> None:
        ids = [p["providerModelId"] for p in bundle["modelProfiles"]]
        ids += [f for p in bundle["modelProfiles"] for f in p["fallbackProviderModelIds"]]
        assert not [i for i in ids if "sonnet-4-6" in i]

    def test_every_skill_ref_is_seeded(self, bundle, skills) -> None:
        for ref in bundle["interfaceAgent"]["version"]["skillRefs"]:
            assert skills[ref["skillId"]]["version"]["version"] == ref["version"]

    def test_its_direct_tools_are_the_catalogue(self, bundle) -> None:
        catalogue = [t["toolId"] for t in bundle["tools"]["entries"]]
        assert bundle["interfaceAgent"]["version"]["directToolIds"] == catalogue


class TestTheAgentPromptCoversCanvasAuthoring:
    """The instructions are the whole system prompt."""

    def test_it_names_the_canvas_tool(self, instructions: str) -> None:
        assert "canvas_apply_edits" in instructions

    def test_it_says_edits_need_no_per_edit_approval_and_saves_ask_first(
        self, instructions: str
    ) -> None:
        assert "do not ask before each edit" in instructions
        for tool in ("canvas_save", "canvas_deploy", "bin_run_pipeline"):
            assert tool in instructions
        assert "asks the user on a card first" in instructions

    def test_it_treats_pipeline_and_workflow_as_one(self, instructions: str) -> None:
        assert "Pipelines and workflows are the same thing" in instructions

    def test_it_says_where_node_and_port_names_come_from(self, instructions: str) -> None:
        assert "list_nodes" in instructions or "get_node_version" in instructions

    def test_it_offers_the_canvas_when_it_is_not_open(self, instructions: str) -> None:
        assert "navigate" in instructions


class TestSkillInstructionsNameRealTools:
    def test_no_skill_uses_an_old_catalogue_id(self, skills) -> None:
        offenders = {
            sid: [w for w in s["version"]["instructions"].split() if w.startswith("tool_")]
            for sid, s in skills.items()
            if "tool_" in s["version"]["instructions"]
        }
        assert not offenders

    def test_every_tool_named_in_an_instruction_exists(self, skills, gateway_operations) -> None:
        known = {oid for oid, _, _ in gateway_operations}
        for sid, skill in skills.items():
            words = {
                w.strip(".,;:()")
                for w in skill["version"]["instructions"].replace("/", " ").split()
            }
            named = {
                w
                for w in words
                if w.islower() and "_" in w and w.split("_")[0] in {"list", "get", "search"}
            }
            assert not named - known, f"{sid} names unknown tools: {named - known}"

    def test_requested_tools_are_catalogue_tools(self, bundle, skills) -> None:
        catalogue = {t["toolId"] for t in bundle["tools"]["entries"]}
        for sid, skill in skills.items():
            assert set(skill["version"]["requestedToolIds"]) <= catalogue, sid

    def test_pipeline_authoring_builds_on_the_canvas(self, skills) -> None:
        text = skills["pipeline-authoring"]["version"]["instructions"]
        for name in (
            "canvas_get_pipeline",
            "canvas_apply_edits",
            "canvas_save",
            "canvas_deploy",
            "bin_add_assets",
            "bin_run_pipeline",
            "list_prompts",
            "create_prompt",
            "descriptive.base",
        ):
            assert name in text, name
        # sourcePath is a dot path; a reference there broke the write node on a test deployment.
        assert "set `sourcePath` to `analysis`" in text
        # The iterative loop: validate, then fix what it reports.
        assert "validation" in text.lower()
        assert "do not attempt to mutate pipelines directly" not in text.lower()


class TestTheToolCatalogueIsTheGatewaySpec:
    def test_one_entry_per_operation(self, bundle, gateway_operations) -> None:
        names = sorted(t["sourceName"] for t in bundle["tools"]["entries"])
        assert names == sorted(oid for oid, _, _ in gateway_operations)

    def test_gateway_names_carry_the_target_and_fit(self, bundle) -> None:
        for tool in bundle["tools"]["entries"]:
            assert tool["gatewayToolName"] == f"medialake-api___{tool['sourceName']}"
            assert len(tool["gatewayToolName"]) <= 64
            assert re.fullmatch(r"[A-Za-z0-9_-]+", tool["gatewayToolName"])

    def test_the_runtime_gate_tools_need_approval(self, bundle) -> None:
        by_name = {t["sourceName"]: t for t in bundle["tools"]["entries"]}
        # save_generated_media: main ebb484ab3 gated the save on a person's
        # approval like the other writes; a POST is only "policy" otherwise,
        # and "write" is not on the default approval list.
        for name in ("update_asset_details", "run_workflow_on_asset", "save_generated_media"):
            assert by_name[name]["approvalNeed"] == "always", name
            assert by_name[name]["effectClass"] == "write"

    def test_the_seeded_approval_list_matches_the_runtimes(
        self, bundle, gateway_operations
    ) -> None:
        """The seeded ``approvalAlways`` and the runtime's ``HITL_TOOL_SUFFIXES``
        are two spellings of one list. Every gateway tool the runtime gates is
        seeded as ``always``, and nothing is seeded ``always`` that the runtime
        would let through. The runtime's local tools (``run_prompt``) are not
        gateway operations and so are excluded here."""
        from hydration import latest_agent_version

        version = latest_agent_version("interface-agent", REPO_ROOT)
        # Read the tuple from the source: importing the module pulls in the
        # container's runtime dependencies.
        import ast

        source = (
            REPO_ROOT
            / "extensions"
            / "agents"
            / "interface-agent"
            / version
            / "src"
            / "agui_runtime.py"
        ).read_text(encoding="utf-8")
        assignment = next(
            node
            for node in ast.parse(source).body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            and any(
                isinstance(t, ast.Name) and t.id == "HITL_TOOL_SUFFIXES"
                for t in (node.targets if isinstance(node, ast.Assign) else [node.target])
            )
        )
        hitl = set(ast.literal_eval(assignment.value))
        operations = {name for name, _m, _p in gateway_operations}
        gated_in_runtime = hitl & operations
        seeded_always = {
            t["sourceName"] for t in bundle["tools"]["entries"] if t["approvalNeed"] == "always"
        }
        assert seeded_always == gated_in_runtime
        assert "run_prompt" in hitl  # a paid model call, local tool

    def test_reads_are_read_and_writes_are_never_read(self, bundle) -> None:
        for tool in bundle["tools"]["entries"]:
            method = tool["route"]["method"]
            expected = "read" if method == "GET" else "write"
            assert tool["effectClass"] == expected == tool["recordedEffectClass"], tool[
                "sourceName"
            ]


class TestEveryExposedToolHasASeededCapability:
    """A gateway tool with no capability on the fail-closed identity is a silent 403."""

    def test_the_spec_exposes_operations(self, gateway_operations) -> None:
        assert len(gateway_operations) >= 15

    def test_every_tool_route_maps_to_a_permission(
        self, gateway_operations, required_permission
    ) -> None:
        unmapped = [
            (oid, m, p)
            for oid, m, p in gateway_operations
            if required_permission(m, re.sub(r"\{[^}]+\}", "x", p)) == "NOT_FOUND"
        ]
        assert not unmapped

    def test_every_tool_permission_is_in_the_gateway_ceiling(
        self, gateway_operations, required_permission
    ) -> None:
        """Gateway calls are authorized by GatewayClientStrategy against
        the 11-permission ceiling, not a seeded service identity."""
        import sys
        from pathlib import Path

        authorizer = (
            Path(__file__).resolve().parents[2] / "backend" / "src" / "auth" / "custom_authorizer"
        )
        sys.path.insert(0, str(authorizer))
        try:
            from strategies.gateway_client_strategy import GATEWAY_CEILING
        finally:
            sys.path.remove(str(authorizer))
        missing = []
        for oid, method, path in gateway_operations:
            need = required_permission(method, re.sub(r"\{[^}]+\}", "x", path))
            if need not in (None, "NOT_FOUND") and need not in GATEWAY_CEILING:
                missing.append(f"{oid} ({method} {path}) needs {need!r}")
        assert not missing, missing

    def test_the_bundle_seeds_no_service_identity(self, bundle) -> None:
        assert "serviceIdentity" not in bundle


class TestSearchBoundsAreInTheInstructions:
    """The agent's search loop is bounded only by prompt text, so each bound is pinned."""

    @pytest.mark.parametrize(
        "phrase",
        [
            "more than three times",
            "two or more sources",
            "pageSize 5",
            "rather than re-running the same words",
            "Do not invent a near-match",
            "ONE clarifying question before",
        ],
    )
    def test_the_bound_is_stated(self, instructions: str, phrase: str) -> None:
        assert phrase in instructions


class TestNothingSeededTripsTheApiFirewall:
    def test_no_traversal_lookalikes(self, bundle, instructions) -> None:
        """Found on a test deployment: the WAF's GenericLFI_BODY rule refuses a run's event batch that
        carries ``../`` or ``..\\`` — and a quoted ellipsis ``"..."`` becomes ``..\\``
        once the batch encodes a tool result that already holds JSON. The run then fails.
        Text the model reads back (instructions, skills, references) must hold none."""
        import json

        texts = [instructions] + [json.dumps(s["version"]) for s in bundle["skills"]]
        for text in texts:
            # Encode twice, as the run's event batch does for a tool result.
            twice = json.dumps(json.dumps(text))
            assert "../" not in twice
            assert "..\\" not in twice, "a quoted ellipsis or dot-dot-backslash"


class TestModelCapabilityGuidance:
    """Found on a live deployment: asked for an Analyze Image pipeline, the assistant listed
    selectable models with ``capability=vision``, got an empty list and told the user no image
    model was available. In the Models Service ``vision`` is the declared capability of label and
    bounding-box detection models; a multimodal LLM that understands images is ``chat``, which is
    what analyze-image's model field asks for. The guidance the agent reads must send it to the
    capability the node declares."""

    NODES_DIR = REPO_ROOT / "extensions" / "nodes"

    @classmethod
    def _declared_capabilities(cls) -> dict[str, set[str]]:
        """``{node: {capability, ...}}`` for every node whose model field declares one."""
        out: dict[str, set[str]] = {}
        for manifest in sorted(cls.NODES_DIR.glob("*/*/node-manifest.json")):
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for field in data.get("parameters") or []:
                if isinstance(field, dict) and isinstance(field.get("capability"), str):
                    out.setdefault(manifest.parts[-3], set()).add(field["capability"])
        return out

    @pytest.fixture(scope="class")
    def selectable_models_text(self) -> str:
        spec = json.loads(GATEWAY_SPEC.read_text(encoding="utf-8"))
        op = spec["paths"]["/models/selectable"]["get"]
        assert op["operationId"] == "list_selectable_models"
        return " ".join([op["description"], *(p["description"] for p in op["parameters"])])

    @pytest.fixture(scope="class")
    def building_blocks(self, skills) -> str:
        refs = skills["pipeline-authoring"]["version"]["references"]
        (ref,) = [r for r in refs if r["path"] == "references/building-blocks.md"]
        return ref["content"]

    @pytest.mark.parametrize(
        "node", ["analyze-image", "analyze-video", "analyze-text", "generate-text"]
    )
    def test_the_named_nodes_really_declare_chat(self, node: str) -> None:
        assert self._declared_capabilities()[node] == {"chat"}

    def test_every_declared_capability_is_named(
        self, selectable_models_text, building_blocks
    ) -> None:
        declared = set().union(*self._declared_capabilities().values())
        assert declared, "no node declares a model capability; the scan is broken"
        for text in (selectable_models_text, building_blocks):
            missing = {c for c in declared if not re.search(rf"\b{re.escape(c)}\b", text)}
            assert not missing, f"capabilities nodes declare but the guidance omits: {missing}"

    def test_image_understanding_is_chat_not_vision(
        self, selectable_models_text, building_blocks
    ) -> None:
        for text in (selectable_models_text, building_blocks):
            assert "chat for analyze-image" in text or "`chat` for analyze-image" in text
            assert not re.search(r"`?vision`? for image", text)
            assert "bounding-box detection" in text
