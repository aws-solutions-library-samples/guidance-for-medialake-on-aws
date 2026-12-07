"""Validation of the shipped asset-embeddings pipeline templates.

These templates are data, not code, so nothing else would catch a typo in a node
type, a handle name, or a version. Each failure below is silent at import time and
only surfaces on a first run, in a place that does not name the template:

* a wrong ``nodeType`` fails catalog resolution at deploy;
* a wrong handle name produces an edge Step Functions wires to nothing, so the
  downstream node receives an empty payload and reports "no vectors";
* a modality that disagrees with the pipeline's own name sends vectors to the
  wrong index;
* an ``execution``/wiring mismatch leaves one branch of the graph dead.

So the tests read the SHIPPED node manifests and assert the templates agree with
them, rather than restating the expected values.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests._support.node_manifests import build_manifest, config_schema_of

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO_ROOT / "extensions" / "nodes"

#: (template id, expected modality, expected execution mode)
EMBEDDING_TEMPLATES = [
    ("asset-embeddings-image-pipeline", "image", "async"),
    ("asset-embeddings-video-pipeline", "video", "async"),
    ("asset-embeddings-audio-pipeline", "audio", "async"),
    ("asset-embeddings-text-pipeline", "text", "sync"),
    # One Marengo call, three families, three indexes. Listed alongside the four
    # single-family pipelines rather than in its own file because every invariant
    # they share — replace-not-accumulate, fail-rather-than-store-nothing, the async
    # wiring, the edge vocabulary — applies to it identically.
    ("marengo-video-embeddings-pipeline", "video", "async"),
]

#: Shipped version per template — one per pipeline. The version numbers are not
#: 1.0.0 because bringing the feature up against live Bedrock cut three earlier
#: ones, each fixing a defect no test could have caught (the platform treats a
#: published release as immutable, so a fix is a new version, not a rewrite):
#:
#:   * edges typed `async_job_handle`/`async_job_result`, which the deploy
#:     validator's DataType enum does not know → every import failed PIPE_007;
#:   * one shared `pipeline_name` variable across three pipelines — variables are
#:     PACKAGE-scoped at import, so all three received one value and two failed
#:     PIPE_003 duplicate-name;
#:   * embed dimension 1024, which is Marengo 2.7's output; 3.0 emits 512 and
#:     exposes no dimension parameter.
#:
#: Only the validated version ships: the intermediates are development
#: artifacts, and publishing a known-broken release into a fresh deployment
#: would be a liability rather than history.
TEMPLATE_VERSIONS = {
    # One shipped version per template. The video, audio and image pipelines start
    # on the `RepresentationRegistered` service event, so embedding follows proxy
    # creation instead of a manual run. The image pipeline sends no
    # `embeddingScopes`: generate-embeddings refuses any scope for modality `image`
    # (Marengo returns a single embedding for stills and rejects the field).
    "asset-embeddings-image-pipeline": "1.0.0",
    "asset-embeddings-video-pipeline": "1.0.0",
    "asset-embeddings-audio-pipeline": "1.0.0",
    "asset-embeddings-text-pipeline": "1.0.0",
    "marengo-video-embeddings-pipeline": "1.0.0",
}


def _body(template_id: str) -> dict:
    path = _PIPELINES / template_id / TEMPLATE_VERSIONS[template_id] / "body.json"
    return json.loads(path.read_text())


def _manifest(node_id: str, version: str) -> dict:
    path = _NODES / node_id / version / "node-manifest.json"
    return json.loads(path.read_text())


def _returned_paths(node_dir: Path) -> set[str]:
    """Output paths a node's handler returns on EVERY path, read from its source.

    The keys every ``NodeOutput(data={...})`` literal carries, plus ``key.sub`` for each key
    whose value is a call to a module function that returns a dict literal.
    """
    tree = ast.parse((node_dir / "src" / "handler.py").read_text())
    returns: dict[str, set[str]] = {}
    for fn in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        keys = [
            {k.value for k in r.value.keys if isinstance(k, ast.Constant)}
            for r in ast.walk(fn)
            if isinstance(r, ast.Return) and isinstance(r.value, ast.Dict)
        ]
        if keys:
            returns[fn.name] = set.intersection(*keys)
    per_output: list[set[str]] = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and getattr(call.func, "id", None) == "NodeOutput"):
            continue
        data = next((kw.value for kw in call.keywords if kw.arg == "data"), None)
        if not isinstance(data, ast.Dict):
            continue
        paths: set[str] = set()
        for key, value in zip(data.keys, data.values, strict=True):
            if not isinstance(key, ast.Constant):
                continue
            paths.add(key.value)
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                paths |= {f"{key.value}.{sub}" for sub in returns.get(value.func.id, set())}
        per_output.append(paths)
    return set.intersection(*per_output) if per_output else set()


def _node(body: dict, instance_id: str) -> dict:
    return next(n for n in body["nodes"] if n["instanceId"] == instance_id)


@pytest.mark.parametrize(("template_id", "modality", "execution"), EMBEDDING_TEMPLATES)
class TestEmbeddingTemplate:
    def test_body_is_valid_json_with_the_required_sections(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        body = _body(template_id)
        assert {"nodes", "edges", "settings"} <= set(body)
        assert body["nodes"], "a pipeline with no nodes deploys to an empty state machine"

    def test_manifest_declares_a_matching_version_and_body_path(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        version = TEMPLATE_VERSIONS[template_id]
        manifest = (_PIPELINES / template_id / version / "manifest.yaml").read_text()
        assert f'declared_version: "{version}"' in manifest
        assert "path: body.json" in manifest
        assert f"standalone_resource_id: {template_id}" in manifest

    def test_is_not_auto_hydrated(self, template_id: str, modality: str, execution: str) -> None:
        """Every embedding pipeline needs a vector index that hydration cannot
        confirm exists, so an auto-hydrated copy would deploy and then fail its
        first run at the store step."""
        manifest = (
            _PIPELINES / template_id / TEMPLATE_VERSIONS[template_id] / "manifest.yaml"
        ).read_text()
        assert "hydration:" not in manifest

    def test_every_node_type_exists_in_the_shipped_catalog(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        for node in _body(template_id)["nodes"]:
            path = _NODES / node["nodeType"] / node["version"] / "node-manifest.json"
            assert path.exists(), f"{node['nodeType']}@{node['version']} is not in extensions/nodes"

    def test_node_category_and_pattern_match_their_manifests(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        """A mismatch makes the SFN generator emit the wrong state kind — e.g. a
        plain task where a task-token wait was intended, which never pauses."""
        for node in _body(template_id)["nodes"]:
            manifest = _manifest(node["nodeType"], node["version"])
            assert node["category"] == manifest["category"], node["instanceId"]
            # manual-trigger is declared `eventbridge` in its manifest but rides as
            # `lambda` in every shipped template, so triggers are exempt: they are
            # filtered out of the state graph entirely.
            if manifest["category"] != "trigger":
                assert node["executionPattern"] == manifest["execution_pattern"], node["instanceId"]

    def test_embed_node_modality_matches_the_template(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        embed = next(
            n for n in _body(template_id)["nodes"] if n["nodeType"] == "generate-embeddings"
        )
        assert embed["configuration"]["modality"] == modality
        assert embed["configuration"]["execution"] == execution

    def test_embed_node_config_validates_against_its_schema(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        """Enum-valued fields are the ones a template can get wrong invisibly."""
        embed = next(
            n for n in _body(template_id)["nodes"] if n["nodeType"] == "generate-embeddings"
        )
        schema = config_schema_of(_manifest("generate-embeddings", embed["version"]))
        properties = schema["properties"]
        config = embed["configuration"]

        for required in schema["required"]:
            assert required in config, f"{required} is required by the node schema"

        for key, value in config.items():
            if key == "label":  # editor-only, not in the node schema
                continue
            assert key in properties, f"'{key}' is not a field on generate-embeddings"
            spec = properties[key]
            if "enum" in spec:
                assert value in spec["enum"], f"{key}={value!r} is not in {spec['enum']}"

    def test_store_node_config_validates_against_its_schema(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        store = next(n for n in _body(template_id)["nodes"] if n["nodeType"] == "store-embeddings")
        properties = config_schema_of(_manifest("store-embeddings", store["version"]))["properties"]
        for key in store["configuration"]:
            if key == "label":
                continue
            assert key in properties, f"'{key}' is not a field on store-embeddings"

    def test_segmented_only_options_are_not_requested_for_single_embedding_modalities(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        """Mirrors the refusal in generate-embeddings' ``_embed_options``.

        Image and text return a single embedding and Marengo rejects the
        segmentation-family fields outright, so the node refuses them at run
        time — a ``NodePermanentError`` on the FIRST execution of a template that
        imported and deployed cleanly. That is exactly how the shipped image
        pipeline failed: an earlier release sent ``embeddingScopes:
        ["asset"]`` next to ``modality: image`` and nothing here disagreed,
        because the schema check above only inspects enum-valued scalars.

        For video and audio — where the fields ARE legal — the same run-time
        refusal exists one level down: a value outside the handler's
        ``EMBEDDING_OPTIONS`` / ``EMBEDDING_SCOPES`` vocabularies raises the same
        permanent error. Both halves are checked here, and the vocabularies are
        read from the shipped handler rather than restated, in this file's own
        tradition, so the two cannot drift.
        """
        import re

        embed = next(
            n for n in _body(template_id)["nodes"] if n["nodeType"] == "generate-embeddings"
        )
        source = (
            _NODES / "generate-embeddings" / embed["version"] / "src" / "handler.py"
        ).read_text()

        def _vocabulary(name: str) -> set[str]:
            match = re.search(rf"{name} = frozenset\(\{{([^}}]*)\}}\)", source)
            assert match, f"failed to parse {name} from generate-embeddings {embed['version']}"
            values = set(re.findall(r'"([a-z_]+)"', match.group(1)))
            assert values, f"{name} parsed empty"
            return values

        segmented = _vocabulary("MEDIA_SEGMENTED_MODALITIES")
        config = embed["configuration"]

        if modality not in segmented:
            offenders = [
                key
                for key, value in (
                    ("embeddingOptions", config.get("embeddingOptions")),
                    ("embeddingScopes", config.get("embeddingScopes")),
                    ("segmentationMethod", config.get("segmentationMethod")),
                    ("fusedEmbedding", config.get("fusedEmbedding")),
                )
                if value
            ]
            assert offenders == [], (
                f"{template_id} sets {offenders} with modality '{modality}'; "
                f"generate-embeddings {embed['version']} refuses these outside "
                f"{sorted(segmented)} and the pipeline fails its first run at the embed step"
            )
            return

        # Segmented modality: the fields are legal, their VALUES still have to be.
        for field, vocabulary_name in (
            ("embeddingOptions", "EMBEDDING_OPTIONS"),
            ("embeddingScopes", "EMBEDDING_SCOPES"),
        ):
            vocabulary = _vocabulary(vocabulary_name)
            unknown = [v for v in config.get(field) or [] if v not in vocabulary]
            assert unknown == [], (
                f"{template_id} requests {field}={unknown}, outside the node's "
                f"{sorted(vocabulary)} — a run-time EmbeddingConfigError on every execution"
            )

    def test_every_edge_handle_exists_on_its_node(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        """The silent failure: an edge naming a handle that does not exist wires to
        nothing, and the target node reports an empty payload rather than an error."""
        body = _body(template_id)
        for edge in body["edges"]:
            source = _node(body, edge["source"])
            target = _node(body, edge["target"])
            source_manifest = _manifest(source["nodeType"], source["version"])
            target_manifest = _manifest(target["nodeType"], target["version"])

            outputs = set(_output_handles(source, source_manifest))
            inputs = {i["name"] for i in target_manifest["connections"]["inputs"]}

            assert edge["sourceHandle"] in outputs, (
                f"{edge['id']}: '{edge['sourceHandle']}' is not an output of "
                f"{source['nodeType']} (has {sorted(outputs)})"
            )
            assert edge["targetHandle"] in inputs, (
                f"{edge['id']}: '{edge['targetHandle']}' is not an input of "
                f"{target['nodeType']} (has {sorted(inputs)})"
            )

    def test_edge_data_types_are_compatible_with_both_ends(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        body = _body(template_id)
        for edge in body["edges"]:
            source = _node(body, edge["source"])
            target = _node(body, edge["target"])
            source_manifest = _manifest(source["nodeType"], source["version"])
            target_manifest = _manifest(target["nodeType"], target["version"])

            # A manifest declares `kinds` + `shape`; `types` is the derived mirror
            # (domain.handles.derived_types), so read it through the model rather
            # than reaching for a key the manifest no longer authors.
            out_types = _output_handles(source, source_manifest)[edge["sourceHandle"]]
            in_types = next(
                _derived_types(i)
                for i in target_manifest["connections"]["inputs"]
                if i["name"] == edge["targetHandle"]
            )
            data_type = edge["dataType"]

            assert data_type == "any" or data_type in out_types, (
                f"{edge['id']}: dataType '{data_type}' is not produced by "
                f"{edge['sourceHandle']} (produces {out_types})"
            )
            assert "any" in in_types or data_type == "any" or data_type in in_types, (
                f"{edge['id']}: dataType '{data_type}' is not accepted by "
                f"{edge['targetHandle']} (accepts {in_types})"
            )

    def test_the_graph_is_connected_and_ends_at_the_store_step(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        """A store step with no inbound edge stores nothing and reports success —
        the exact failure mode the whole feature has to avoid."""
        body = _body(template_id)
        targets = {e["target"] for e in body["edges"]}
        sources = {e["source"] for e in body["edges"]}
        store = next(n for n in body["nodes"] if n["nodeType"] == "store-embeddings")

        assert store["instanceId"] in targets, "the store step has no inbound edge"
        assert store["instanceId"] not in sources, "the store step should be terminal"

        # Every non-trigger node is reachable.
        for node in body["nodes"]:
            if node["category"] == "trigger":
                continue
            assert node["instanceId"] in targets, f"{node['instanceId']} is unreachable"

    def test_instance_ids_and_aliases_are_unique(
        self, template_id: str, modality: str, execution: str
    ) -> None:
        body = _body(template_id)
        ids = [n["instanceId"] for n in body["nodes"]]
        aliases = [n["alias"] for n in body["nodes"]]
        assert len(ids) == len(set(ids))
        # Aliases become Step Functions state names, so a duplicate is a hard
        # CreateStateMachine failure at deploy.
        assert len(aliases) == len(set(aliases))


def _derived_types(handle: dict) -> list[str]:
    """The legacy type list for a manifest handle, derived from kinds + shape."""
    out = list(handle.get("kinds") or ["any"])
    if handle.get("shape"):
        out.append(handle["shape"])
    return out


def _output_handles(node: dict, manifest: dict) -> dict[str, list[str]]:
    """Every output handle one node instance offers, with its derived types.

    The manifest's static outputs, plus, for a node declaring ``dynamic_outputs`` (as
    conditional-branch does), one handle per configured entry named ``name_prefix`` plus
    the entry's ``name_from`` field (``branch_<id>``). Derived from the instance's own
    configuration, so an edge naming a branch the node does not define fails here.
    """
    connections = manifest["connections"]
    handles = {o["name"]: _derived_types(o) for o in connections["outputs"]}
    spec = connections.get("dynamic_outputs") or {}
    if spec.get("enabled"):
        template = spec.get("output_template") or {}
        types = list(template.get("types") or ["any"])
        for name in spec.get("static_outputs") or []:
            handles.setdefault(name, types)
        for entry in node["configuration"].get(spec["source_field"]) or []:
            handles[f"{template['name_prefix']}{entry[template['name_from']]}"] = types
    return handles


class TestAsyncWiring:
    """The three media pipelines must be wired for the asynchronous path."""

    @pytest.mark.parametrize(
        "template_id",
        [
            "asset-embeddings-image-pipeline",
            "asset-embeddings-video-pipeline",
            "asset-embeddings-audio-pipeline",
        ],
    )
    def test_job_handle_flows_through_a_wait_node_into_the_store(self, template_id: str) -> None:
        body = _body(template_id)
        embed = next(n for n in body["nodes"] if n["nodeType"] == "generate-embeddings")
        wait = next(n for n in body["nodes"] if n["nodeType"] == "wait-for-async-job")
        store = next(n for n in body["nodes"] if n["nodeType"] == "store-embeddings")

        embed_to_wait = next(e for e in body["edges"] if e["source"] == embed["instanceId"])
        assert embed_to_wait["sourceHandle"] == "job_handle"
        assert embed_to_wait["target"] == wait["instanceId"]
        assert embed_to_wait["targetHandle"] == "job_handle"

        wait_to_store = next(e for e in body["edges"] if e["source"] == wait["instanceId"])
        assert wait_to_store["sourceHandle"] == "completion_result"
        assert wait_to_store["target"] == store["instanceId"]
        assert wait_to_store["targetHandle"] == "completion_result"

    @pytest.mark.parametrize(
        ("template_id", "minimum_timeout"),
        [
            # Marengo on a two-hour programme with two embedding families is real
            # provider work; a short timeout kills healthy jobs.
            ("asset-embeddings-video-pipeline", 7200),
            ("asset-embeddings-audio-pipeline", 3600),
            ("asset-embeddings-image-pipeline", 600),
        ],
    )
    def test_wait_timeout_is_generous_enough_for_the_modality(
        self, template_id: str, minimum_timeout: int
    ) -> None:
        body = _body(template_id)
        wait = next(n for n in body["nodes"] if n["nodeType"] == "wait-for-async-job")
        assert wait["configuration"]["timeout_seconds"] >= minimum_timeout

    @pytest.mark.parametrize(
        "template_id",
        [
            "asset-embeddings-image-pipeline",
            "asset-embeddings-video-pipeline",
            "asset-embeddings-audio-pipeline",
        ],
    )
    def test_pipeline_timeout_exceeds_the_wait_timeout(self, template_id: str) -> None:
        """Otherwise the execution times out while the wait step is still legally
        waiting, and the job's result is discarded after it was paid for."""
        body = _body(template_id)
        wait = next(n for n in body["nodes"] if n["nodeType"] == "wait-for-async-job")
        assert body["settings"]["timeout"] > wait["configuration"]["timeout_seconds"]


class TestSyncWiring:
    """The text pipeline must be wired for the inline path."""

    def test_embeddings_envelope_flows_straight_into_the_store(self) -> None:
        body = _body("asset-embeddings-text-pipeline")
        embed = next(n for n in body["nodes"] if n["nodeType"] == "generate-embeddings")
        store = next(n for n in body["nodes"] if n["nodeType"] == "store-embeddings")

        edge = next(e for e in body["edges"] if e["source"] == embed["instanceId"])
        assert edge["sourceHandle"] == "embeddings"
        assert edge["target"] == store["instanceId"]
        assert edge["targetHandle"] == "embeddings"

    def test_no_wait_node_is_present(self) -> None:
        """A wait node on the inline path would never receive a job handle and
        would sit until its own timeout."""
        body = _body("asset-embeddings-text-pipeline")
        assert not any(n["nodeType"] == "wait-for-async-job" for n in body["nodes"])

    def test_the_text_is_sourced_from_the_transcript_step(self) -> None:
        body = _body("asset-embeddings-text-pipeline")
        embed = next(n for n in body["nodes"] if n["nodeType"] == "generate-embeddings")
        text = embed["configuration"]["text"]
        transcribe = next(n for n in body["nodes"] if n["nodeType"] == "transcribe-audio")
        # The reference must name the transcribe node's actual alias, or it
        # resolves to the literal template string and the model embeds "{{...}}".
        assert text.startswith("{{nodes.")
        assert f"{{{{nodes.{transcribe['alias']}." in text

    def test_the_transcript_reference_is_a_key_the_node_returns(self) -> None:
        """The node's declared output schema is not enough: transcribe-audio declares
        `transcript_summary.text`, but the handler never returns it, so the reference never resolved
        and every run failed at the embed step. Read what the handler actually returns."""
        body = _body("asset-embeddings-text-pipeline")
        embed = next(n for n in body["nodes"] if n["nodeType"] == "generate-embeddings")
        transcribe = next(n for n in body["nodes"] if n["nodeType"] == "transcribe-audio")
        prefix = f"{{{{nodes.{transcribe['alias']}.output."
        text = embed["configuration"]["text"]
        assert text.startswith(prefix) and text.endswith("}}")
        path = text[len(prefix) : -2].split(".")
        returned = _returned_paths(_NODES / "transcribe-audio" / transcribe["version"])
        assert ".".join(path) in returned, (
            f"transcribe-audio {transcribe['version']} returns no {'.'.join(path)!r} on every "
            f"path; it returns {sorted(returned)}"
        )


def _shipped_conditional_branch(version: str, monkeypatch: pytest.MonkeyPatch):
    """``route(config, data) -> handle``, answered by the shipped conditional-branch handler.

    ``@node_handler`` wraps the routing in S3 input assembly and event publishing; the
    routing itself is a plain function, so a stand-in ``node_middleware`` whose decorator
    returns it unchanged lets the shipped module load and run here.
    """

    class _Output:
        def __init__(self, data=None, routing_key=None, **_ignored):
            self.data = data
            self.routing_key = routing_key

    stand_in = ModuleType("node_middleware")
    stand_in.NodeContext = stand_in.NodeInput = object
    stand_in.NodeOutput = _Output
    stand_in.node_handler = lambda handler: handler
    monkeypatch.setitem(sys.modules, "node_middleware", stand_in)

    path = _NODES / "conditional-branch" / version / "src" / "handler.py"
    spec = importlib.util.spec_from_file_location(f"_conditional_branch_{version}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def route(config: dict, data: dict) -> str:
        ctx = SimpleNamespace(config=config, logger=logging.getLogger(__name__))
        return module.handler(ctx, SimpleNamespace(data=data)).routing_key

    return route


class TestTheNoSpeechRoute:
    """An asset with no speech ends the text run instead of failing it.

    transcribe-audio reports silence as a result (``text`` "", ``character_count`` 0,
    status "empty"), but generate-embeddings refuses an empty ``text`` and no node takes a
    run condition. So ``check_speech``, a conditional-branch, sends a transcript of zero
    characters past the embed step to the store step, which reports skipped because its
    ``failOnEmpty`` is off. The rule is evaluated by the shipped conditional-branch handler,
    not restated here.
    """

    @staticmethod
    def _nodes() -> tuple[dict, dict, dict, dict, dict]:
        body = _body("asset-embeddings-text-pipeline")
        by_type = {n["nodeType"]: n for n in body["nodes"]}
        return (
            body,
            by_type["transcribe-audio"],
            by_type["conditional-branch"],
            by_type["generate-embeddings"],
            by_type["store-embeddings"],
        )

    def test_the_check_routes_between_the_transcript_and_the_embed_step(self) -> None:
        body, transcribe, check, embed, store = self._nodes()
        routes = {
            (e["source"], e["sourceHandle"]): (e["target"], e["targetHandle"])
            for e in body["edges"]
            if e["source"] in {transcribe["instanceId"], check["instanceId"]}
        }
        assert routes == {
            (transcribe["instanceId"], "transcript"): (check["instanceId"], "input"),
            (check["instanceId"], "default"): (embed["instanceId"], "upstream_result"),
            (check["instanceId"], "branch_no_speech"): (store["instanceId"], "embeddings"),
        }

    def test_the_rule_routes_exactly_an_empty_transcript_to_the_store(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A transcript without ``character_count`` takes the default route on purpose:
        the embed step then fails loudly, where a rule matching on the field's absence
        would skip every asset without a word if the field were ever renamed."""
        _, transcribe, check, _, _ = self._nodes()
        config = check["configuration"]
        declared = {
            field["path"]
            for output in _manifest("transcribe-audio", transcribe["version"])["connections"][
                "outputs"
            ]
            for field in output.get("output_schema") or []
        }
        for branch in config["branches"]:
            assert branch["field"] in declared, f"transcribe-audio does not emit {branch['field']}"

        route = _shipped_conditional_branch(check["version"], monkeypatch)
        silence = {"text": "", "character_count": 0, "status": "empty", "skipped": True}
        speech = {"text": "Hello.", "character_count": 6, "status": "completed", "skipped": False}
        assert route(config, silence) == "branch_no_speech"
        assert route(config, speech) == "default"
        assert route(config, {"text": "Hello.", "status": "completed"}) == "default"

    def test_only_the_no_speech_route_reaches_the_store_without_vectors(self) -> None:
        """Why ``failOnEmpty`` is off here and on in every other embedding pipeline.

        The generator orders a node's input sources primary-first, and the primary is what
        the node reads as its input. The embed step's edge must be the primary one: were
        the check's pass-through primary, every transcript with speech would reach the
        store as a payload with no vectors and be skipped. On the no-speech route the
        embed step never ran, so the primary input is absent and the store reports
        skipped. The embed step runs inline and fails when the model returns no vectors,
        so the route through it cannot hand the store an empty batch.
        """
        body, _, check, embed, store = self._nodes()
        inbound = [e for e in body["edges"] if e["target"] == store["instanceId"]]
        assert {e["source"]: e["isPrimary"] for e in inbound} == {
            embed["instanceId"]: True,
            check["instanceId"]: False,
        }
        assert len(inbound) == 2
        assert store["configuration"]["failOnEmpty"] is False
        assert embed["configuration"]["execution"] == "sync"


class TestModelSelection:
    def test_media_pipelines_use_an_async_only_multimodal_model(self) -> None:
        """Marengo is the only Bedrock family that embeds video/audio/image, and it
        is asynchronous-only — which is why those pipelines carry a wait step."""
        for template_id in (
            "asset-embeddings-image-pipeline",
            "asset-embeddings-video-pipeline",
            "asset-embeddings-audio-pipeline",
        ):
            embed = next(
                n for n in _body(template_id)["nodes"] if n["nodeType"] == "generate-embeddings"
            )
            model_id = embed["configuration"]["model"]["providerModelId"]
            assert "marengo" in model_id.lower(), template_id

    def test_text_pipeline_uses_a_synchronous_text_model(self) -> None:
        embed = next(
            n
            for n in _body("asset-embeddings-text-pipeline")["nodes"]
            if n["nodeType"] == "generate-embeddings"
        )
        model_id = embed["configuration"]["model"]["providerModelId"]
        assert "marengo" not in model_id.lower()
        assert "embed" in model_id.lower()

    def test_every_pipeline_requests_the_baseline_index_dimension(self) -> None:
        """CDK seeds the default tenant's vector indexes at 512 dimensions —
        Marengo 3.0's fixed output size (reduced from 2.7's 1024; the model
        exposes no dimension parameter). A template stating anything else is
        misleading metadata: the value is advisory for Marengo, but a mismatch
        with the seeded index geometry fails validation at the store step for
        any model that does honor it."""
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            embed = next(
                n for n in _body(template_id)["nodes"] if n["nodeType"] == "generate-embeddings"
            )
            assert embed["configuration"]["dimension"] == 512, template_id


class TestReplacementSemantics:
    def test_every_pipeline_replaces_rather_than_accumulates(self) -> None:
        """Segment counts change between model versions, so without this a re-embed
        leaves orphaned clip vectors that keep matching queries forever."""
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            store = next(
                n for n in _body(template_id)["nodes"] if n["nodeType"] == "store-embeddings"
            )
            assert store["configuration"]["replaceAssetVectors"] is True, template_id

    def test_every_pipeline_fails_rather_than_storing_nothing(self) -> None:
        """Storing nothing looks exactly like working semantic search until
        somebody searches."""
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            if template_id == "asset-embeddings-text-pipeline":
                continue  # its no-speech route: see TestTheNoSpeechRoute
            store = next(
                n for n in _body(template_id)["nodes"] if n["nodeType"] == "store-embeddings"
            )
            assert store["configuration"]["failOnEmpty"] is True, template_id

    def test_no_pipeline_pins_a_physical_destination(self) -> None:
        """Which index holds a family is tenant configuration, not template content.

        Pinning an `indexId` in a shipped template would make that configuration a
        template migration, so the store node takes a routing table of logical ALIASES, which is the same principle one level
        up: an alias survives a rebuild, a re-shard or a backend swap, because the
        route's targets change underneath it.
        """
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            store = next(
                n for n in _body(template_id)["nodes"] if n["nodeType"] == "store-embeddings"
            )
            configuration = store["configuration"]
            assert "indexId" not in configuration or configuration["indexId"] == "", template_id
            for rule in configuration.get("routes") or []:
                alias = rule.get("routeAlias") or ""
                assert not alias.startswith(("vec-osm-", "vec-s3-")), (
                    f"{template_id} routes to '{alias}', which is a PHYSICAL index name. "
                    "Route to the logical alias so a rebuild does not need a template edit."
                )


class TestNodeRegistration:
    def test_both_new_nodes_are_registered_for_the_build(self) -> None:
        """Without a build-manifest entry the node is never packaged, the seeder
        skips it, and every pipeline referencing it fails catalog resolution."""
        manifest = build_manifest()
        registered = {(n["node_id"], n["version"]) for n in manifest["nodes"]}
        assert ("generate-embeddings", "1.0.0") in registered
        assert ("store-embeddings", "1.0.0") in registered

    def test_every_node_version_a_template_names_is_registered(self) -> None:
        """The join that actually fails a deploy.

        A template naming an unregistered (node, version) pair imports and then fails
        catalog resolution at run time. Derived from the templates rather than listed,
        so a future template cannot reference an unbuilt node and pass.
        """
        manifest = build_manifest()
        registered = {(n["node_id"], n["version"]) for n in manifest["nodes"]}
        # Trigger nodes are platform built-ins, not build-manifest entries.
        builtin = {"manual-trigger", "event-trigger", "schedule-trigger", "service-event-trigger"}
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            for node in _body(template_id)["nodes"]:
                pair = (node["nodeType"], node["version"])
                if node["nodeType"] in builtin:
                    continue
                assert pair in registered, (
                    f"{template_id} uses {pair}, whose manifest declares no `build` "
                    "block — it will never be packaged"
                )

    def test_registered_source_paths_exist(self) -> None:
        manifest = build_manifest()
        for entry in manifest["nodes"]:
            if entry["node_id"] in {"generate-embeddings", "store-embeddings"}:
                assert (_REPO_ROOT / entry["source_path"] / "handler.py").exists()


# ---------------------------------------------------------------------------
# Marengo embeddings suite (TemplatePackage)
# ---------------------------------------------------------------------------

_PACKAGE = (
    _REPO_ROOT
    / "extensions"
    / "templates"
    / "packages"
    / "marengo-embeddings-suite"
    / "1.0.0"
    / "manifest.yaml"
)


def _package_manifest():
    """Parse the package manifest with the platform's own model.

    Uses `TemplatePackageSource` rather than raw YAML so a field the schema does
    not accept fails here, at commit time, instead of at publish.
    """
    import yaml
    from domain.manifests import TemplatePackageSource

    return TemplatePackageSource.model_validate(yaml.safe_load(_PACKAGE.read_text()))


class TestMarengoEmbeddingsSuite:
    def test_manifest_parses_against_the_platform_model(self) -> None:
        manifest = _package_manifest()
        assert manifest.kind == "TemplatePackage"
        assert manifest.metadata.package_id == "marengo-embeddings-suite"

    def test_bundles_exactly_the_three_marengo_modalities(self) -> None:
        """Text is deliberately excluded: it embeds with a synchronous text model,
        not Marengo, and needs a transcription provider onboarded first."""
        refs = {r.resource_ref for r in _package_manifest().spec.resources}
        assert refs == {
            "asset-embeddings-video-pipeline",
            "asset-embeddings-image-pipeline",
            "asset-embeddings-audio-pipeline",
        }

    def test_every_referenced_resource_actually_ships(self) -> None:
        """The reference-integrity check nothing else performs.

        A `resource_ref` naming a resource that is not in the catalog publishes
        cleanly and fails at import — by which point the package looks broken
        rather than mis-authored.
        """
        for resource in _package_manifest().spec.resources:
            version = TEMPLATE_VERSIONS[resource.resource_ref]
            path = _PIPELINES / resource.resource_ref / version / "manifest.yaml"
            assert path.exists(), f"{resource.resource_ref} is referenced but not shipped"

    def test_referenced_versions_satisfy_their_ranges(self) -> None:
        """A `^1.0.0` range against a resource that only ships 2.x resolves to
        nothing, and the import fails with "no eligible version"."""
        for resource in _package_manifest().spec.resources:
            version = TEMPLATE_VERSIONS[resource.resource_ref]
            manifest = (_PIPELINES / resource.resource_ref / version / "manifest.yaml").read_text()
            assert f'declared_version: "{version}"' in manifest
            # ^1.0.0: the only shipped line, whose trigger is the
            # RepresentationRegistered service event the package description names.
            assert resource.version_range == "^1.0.0", resource.resource_ref
            assert version.startswith("1.0."), resource.resource_ref

    def test_declares_the_capabilities_its_resources_need(self) -> None:
        """`indexes` is the one that matters: every store step writes into a vector
        index, so a deployment without that domain has nowhere for the vectors to
        land."""
        capabilities = set(_package_manifest().spec.availability.required_capabilities)
        assert {"pipelines", "indexes"} <= capabilities

    def test_is_not_auto_hydrated(self) -> None:
        """Hydration instantiates content with nobody present, but every pipeline
        here needs a pre-existing vector index of matching modality and dimension —
        and no audio index is provisioned at deploy time."""
        raw = _PACKAGE.read_text()
        assert "hydration:" not in raw

    def test_requires_no_activation_bindings(self) -> None:
        """Marengo is reached through Bedrock with the deployment's own IAM role, so
        there is no API key to store and nothing for an activation gate to wait on.
        `require-bindings` would park every import forever."""
        assert _package_manifest().spec.import_policy.activation == "none"

    def test_each_pipeline_remains_importable_on_its_own(self) -> None:
        """`whole-package-only` refuses a subset of the PACKAGE; it must not remove
        the standalone route. Each pipeline is also published as its own
        StandaloneResource, which is the platform's sanctioned escape hatch for a
        tenant that only embeds one modality.
        """
        assert _package_manifest().spec.import_policy.mode == "whole-package-only"
        for resource in _package_manifest().spec.resources:
            standalone = (
                _PIPELINES
                / resource.resource_ref
                / TEMPLATE_VERSIONS[resource.resource_ref]
                / "manifest.yaml"
            ).read_text()
            assert "kind: StandaloneResource" in standalone
            assert f"standalone_resource_id: {resource.resource_ref}" in standalone

    def test_logical_ids_are_unique(self) -> None:
        ids = [r.logical_id for r in _package_manifest().spec.resources]
        assert len(ids) == len(set(ids))


# ---------------------------------------------------------------------------
# Baseline vector indexes: CDK construct <-> bootstrap seeder agreement
# ---------------------------------------------------------------------------


class TestTheVectorPlaneCoversEveryShippedPipeline:
    """Every shipped embedding pipeline must have somewhere to write.

    This REPLACES a lockstep check between two hand-maintained lists — the literal
    `CfnIndex` blocks in `s3_vector_store.py` and `BASELINE_INDEXES` in the bootstrap
    seeder. Both are gone: the physical indexes and the registry records now derive
    from ONE source, `backend/src/indexes/infra/vector_mappings.SYSTEM_VECTOR_INDEXES`,
    so the two-list drift that class existed to catch can no longer occur.

    The derivation's own totality is asserted where it happens, not here:
    `infra/tests/test_vector_plane_topology.py` pins that every declaration is
    registered under exactly one backend, that every route points at a declared
    index, and that every route target names a physical name the provisioner
    actually creates. `backend/tests/indexes/workers/test_bootstrap_indexes.py` pins
    that the seeded rows validate and land under the keys the repositories read.

    What is left for THIS file is the join those cannot see: a shipped template
    naming a route alias that the declarations do not provide. That is a template
    authoring error, and it fails at the store step on first run.
    """

    @staticmethod
    def _declared_aliases() -> set[str]:
        """Every route alias the vector plane seeds, from the canonical module."""
        import importlib.util
        import sys

        path = _REPO_ROOT / "backend" / "src" / "indexes" / "infra" / "vector_mappings.py"
        assert path.exists(), f"canonical declarations not found at {path}"
        spec = importlib.util.spec_from_file_location("_vector_mappings_under_test", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        # Registered before exec: a dataclass or StrEnum in the module would resolve
        # its own module through `sys.modules[cls.__module__]` while its body runs.
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(spec.name, None)
        return {route["alias"] for route in module.SYSTEM_VECTOR_ROUTES}

    @staticmethod
    def _referenced_aliases() -> dict[str, set[str]]:
        """Every route alias each shipped embedding template asks to write to."""
        found: dict[str, set[str]] = {}
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            aliases: set[str] = set()
            for node in _body(template_id)["nodes"]:
                if node["nodeType"] != "store-embeddings":
                    continue
                for rule in node["configuration"].get("routes") or []:
                    alias = rule.get("routeAlias") or rule.get("route_alias")
                    if alias:
                        aliases.add(alias)
            found[template_id] = aliases
        return found

    def test_every_alias_a_template_names_is_actually_declared(self) -> None:
        """A typo here is a pipeline that deploys cleanly and fails on first write."""
        declared = self._declared_aliases()
        for template_id, aliases in self._referenced_aliases().items():
            missing = sorted(aliases - declared)
            assert not missing, (
                f"{template_id} routes to {missing}, which the vector plane does not "
                f"declare. Available: {sorted(declared)}"
            )

    def test_the_three_marengo_families_are_all_declared(self) -> None:
        """One Marengo call returns three families; each needs its own index."""
        declared = self._declared_aliases()
        assert {
            "video-visual-segment",
            "video-audio-segment",
            "video-text-segment",
        } <= declared

    def test_at_least_one_template_actually_uses_the_split(self) -> None:
        """Guards the guard: aliases declared and referenced by nothing prove little.

        Three indexes provisioned and queried by no pipeline is precisely the mistake
        `search_platform.py` records for `search-0001` / `collections-0001` /
        `connectors-0001`.
        """
        referenced = self._referenced_aliases()
        multi = {t: a for t, a in referenced.items() if len(a) >= 3}
        assert multi, (
            "no shipped template routes three families to three indexes; the split "
            f"is unexercised. Per-template aliases: {referenced}"
        )


class TestEdgeVocabularyMatchesThePlatformValidator:
    """Edge ``dataType`` values must exist in the deploy validator's vocabulary.

    The templates once shipped
    edges typed ``async_job_handle`` / ``async_job_result`` — valid *handle* types
    in the node manifests, and accepted by the manifest-level compatibility test
    above — but the pipelines deploy validator checks ``edge.data_type`` against
    its own ``DataType`` enum, which has no async entries. Every pipeline failed
    import with PIPE_007. The platform convention (see default-video-pipeline) is
    ``dataType: "any"`` on submit→wait→store edges, with the handle names carrying
    the real contract.

    The vocabulary is read from the validator's source rather than restated, so a
    platform change fails here instead of at the next live import.
    """

    @staticmethod
    def _validator_vocabulary() -> set[str]:
        import re

        source = (
            _REPO_ROOT / "backend" / "src" / "pipelines" / "domain" / "validation.py"
        ).read_text()
        # Everything between `class DataType(` and the next class/def at module
        # level — a blank-line split truncates at the docstring.
        enum_body = re.split(
            r"\n(?:class |def )", source.split("class DataType(", 1)[1], maxsplit=1
        )[0]
        return set(re.findall(r'=\s*"([a-z_]+)"', enum_body))

    def test_the_vocabulary_was_actually_parsed(self) -> None:
        vocabulary = self._validator_vocabulary()
        assert {"any", "data", "video"} <= vocabulary

    def test_every_edge_uses_a_type_the_validator_recognises(self) -> None:
        vocabulary = self._validator_vocabulary()
        offenders = []
        for template_id, _, _ in EMBEDDING_TEMPLATES:
            for edge in _body(template_id)["edges"]:
                if edge["dataType"] not in vocabulary:
                    offenders.append(f"{template_id}:{edge['id']} ({edge['dataType']})")
        assert offenders == [], (
            "edges typed outside the deploy validator's DataType enum — these fail "
            f"import with PIPE_007: {offenders}"
        )


class TestPackageVariableScoping:
    """Variables are PACKAGE-scoped at import, so names must not collide.

    All three pipelines once declared
    the variable ``pipeline_name``, and the importer applies one value per
    variable NAME across the whole package. So one supplied value (or, worse, one
    resource's *default*) named all three pipelines: the first resource created
    "Asset-Embeddings-Video" — from the AUDIO pipeline, using the video default —
    and the other two failed PIPE_003 duplicate-name. The preview had even warned
    ("variable 'pipeline_name' has conflicting defaults across …").

    The rule these tests pin: within one package, every display-name variable is
    unique per resource, and its default names its own resource.
    """

    def test_display_name_variables_are_unique_across_the_package(self) -> None:
        import yaml

        seen: dict[str, str] = {}
        for resource in _package_manifest().spec.resources:
            manifest = yaml.safe_load(
                (
                    _PIPELINES
                    / resource.resource_ref
                    / TEMPLATE_VERSIONS[resource.resource_ref]
                    / "manifest.yaml"
                ).read_text()
            )
            for variable in manifest["spec"].get("variables", []):
                name = variable["name"]
                assert name not in seen, (
                    f"variable '{name}' is declared by both {seen[name]} and "
                    f"{resource.resource_ref}; package-scoped variables collide at "
                    "import and one default names every pipeline"
                )
                seen[name] = resource.resource_ref

    def test_each_default_names_its_own_pipeline(self) -> None:
        """The audio pipeline defaulting to 'Asset-Embeddings-Video' is exactly
        the confusion the collision produced."""
        import yaml

        for resource in _package_manifest().spec.resources:
            modality = resource.logical_id.rsplit(".", 1)[-1]  # pipeline.embeddings.video → video
            manifest = yaml.safe_load(
                (
                    _PIPELINES
                    / resource.resource_ref
                    / TEMPLATE_VERSIONS[resource.resource_ref]
                    / "manifest.yaml"
                ).read_text()
            )
            for variable in manifest["spec"].get("variables", []):
                if variable.get("substitute_into") == "display_name":
                    assert modality in variable["name"], (
                        f"{resource.resource_ref}: display variable '{variable['name']}' "
                        f"does not carry its modality '{modality}'"
                    )
                    assert modality.capitalize() in variable["default"], (
                        f"{resource.resource_ref}: default '{variable['default']}' does "
                        f"not name its own modality"
                    )
