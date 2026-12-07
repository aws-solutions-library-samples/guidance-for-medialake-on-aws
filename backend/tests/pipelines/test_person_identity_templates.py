"""The shipped person-identity pipeline templates, run through the real validators.

These templates are data, so nothing else would catch a typo in a node type, a handle
name or a version — and every such mistake is silent at import time and surfaces on a
first run in a place that does not name the template:

* a wrong ``nodeType`` fails catalog resolution at deploy (PIPE_014);
* a wrong handle name is an edge Step Functions wires to nothing, so the downstream node
  receives an empty payload and reports an asset with no faces in it;
* a ``face_*`` connection type on the wrong end is PIPE_007 — and those types are unknown
  to the supertype map, so they are compatible only on an exact match or against ``any``,
  which is exactly the mistake that is easy to make between the plan and detect steps;
* a required input left unconnected is PIPE_009, except on a ``map-items`` processor,
  which is fed by the Map rather than by an edge.

So the tests read the SHIPPED node manifests and the real
``validate_pipeline_configuration``, rather than restating expected values.

The sampling-interval agreement test is the one that is not about a typo: the frame
capture interval, the frame-manifest interval and the plan step's timestamp arithmetic are
three expressions of one physical fact, and a template that let them drift would shift
every appearance by a growing offset with no error anywhere.

"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from domain.models import EdgeConfig, NodeConfig
from domain.validation import validate_pipeline_configuration

from tests._support.node_manifests import config_schema_of

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_PACKAGES = _REPO_ROOT / "extensions" / "templates" / "packages"
_NODES = _REPO_ROOT / "extensions" / "nodes"

#: The templates the person-identity-suite package ships, and the capability each one
#: carries. ``reads_collection`` is the policy boundary the split exists for.
#:
#: The two identity pipelines are ALTERNATIVES, not a progression: one resolves unattended
#: and needs ``faces.unattended_identities``, the other asks a person and deliberately does
#: not.
TEMPLATES = [
    ("face-appearances-video-pipeline", "1.0.0", False),
    ("face-appearances-image-pipeline", "1.0.0", False),
    ("person-identity-pipeline", "1.0.0", True),
    ("person-identity-review-pipeline", "1.0.0", True),
]

PACKAGE_ID = "person-identity-suite"
PACKAGE_VERSION = "1.0.0"

#: One row per package RESOURCE REF, at the highest version shipped for it. The package
#: declares each pipeline once with a `^1.0.0` range, so a ref resolves to ONE version at
#: import even when several versions are shipped — which is why the package-level
#: assertions key on the ref, while TEMPLATES has a row per shipped version.
PACKAGE_RESOURCES = [
    (template_id, max(v for t, v, _ in TEMPLATES if t == template_id))
    for template_id in dict.fromkeys(t for t, _, _ in TEMPLATES)
]

#: Nodes that read or write the persistent tenant face collection. Their ABSENCE is what
#: makes the appearance pipelines safe to authorise separately, so the test asserts on
#: absence rather than on a flag.
COLLECTION_NODES = frozenset({"face-suggest", "face-resolve"})


def _template_dir(template_id: str, version: str) -> Path:
    return _PIPELINES / template_id / version


def _body(template_id: str, version: str) -> dict[str, Any]:
    return json.loads((_template_dir(template_id, version) / "body.json").read_text())


def _manifest_text(template_id: str, version: str) -> str:
    return (_template_dir(template_id, version) / "manifest.yaml").read_text()


def _node_manifest(node_type: str, version: str) -> dict[str, Any]:
    return json.loads((_NODES / node_type / version / "node-manifest.json").read_text())


def _node(body: dict[str, Any], instance_id: str) -> dict[str, Any]:
    return next(n for n in body["nodes"] if n["instanceId"] == instance_id)


def _variable_bound(template_id: str, version: str, name: str, key: str) -> float:
    """A declared variable's ``default``/``minimum``/``maximum``, from the source manifest.

    Read from the manifest rather than restated in the test: a bound asserted against a
    literal here would still pass after somebody raised the manifest's value, which is
    exactly the change that could put a fan-out over the history quota.
    """
    import yaml

    manifest = yaml.safe_load(_manifest_text(template_id, version))
    declaration = next(v for v in manifest["spec"]["variables"] if v["name"] == name)
    if key == "default":
        return declaration["default"]
    return declaration["validation"][key]


def _catalog_node_ids() -> set[str]:
    """Every node id the shipped catalog publishes.

    Read from the manifest BODY, not from directory names: ``video-media-info/`` publishes
    ``node_id: source-media-info``, so a directory-name catalog would disagree with what
    the seeder actually registers.
    """
    ids: set[str] = set()
    for path in _NODES.rglob("node-manifest.json"):
        node_id = json.loads(path.read_text()).get("node_id")
        if node_id:
            ids.add(str(node_id))
    return ids


def _connection(entry: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        name=entry["name"],
        types=list(entry.get("types") or ["any"]),
        # The platform model defaults `required` to True when a manifest omits it, and
        # that default is load-bearing for PIPE_009 — mirroring it here is what makes this
        # test see the same graph the deploy validator does.
        required=bool(entry.get("required", True)),
        max_connections=int(entry.get("max_connections", -1)),
    )


def _node_definitions(body: dict[str, Any]) -> dict[str, SimpleNamespace]:
    """A node_type → definition map for the node types this body uses."""
    definitions: dict[str, SimpleNamespace] = {}
    for node in body["nodes"]:
        manifest = _node_manifest(node["nodeType"], node["version"])
        connections = manifest.get("connections") or {}
        definitions[node["nodeType"]] = SimpleNamespace(
            connections=SimpleNamespace(
                inputs=[_connection(i) for i in connections.get("inputs") or []],
                outputs=[_connection(o) for o in connections.get("outputs") or []],
                dynamic_outputs=None,
            )
        )
    return definitions


def _configs(body: dict[str, Any]) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    nodes = [
        NodeConfig(
            instance_id=n["instanceId"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n.get("executionPattern", "lambda"),
            position=n.get("position", {}),
            configuration=n.get("configuration", {}),
            retry_policy=None,
            version=n.get("version"),
        )
        for n in body["nodes"]
    ]
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e.get("sourceHandle", "") or "",
            target=e["target"],
            target_handle=e.get("targetHandle", "") or "",
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", False),
        )
        for e in body["edges"]
    ]
    return nodes, edges


@pytest.mark.parametrize(("template_id", "version", "reads_collection"), TEMPLATES)
class TestShippedTemplate:
    def test_the_body_has_the_sections_a_pipeline_needs(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        body = _body(template_id, version)
        assert {"nodes", "edges", "settings"} <= set(body)
        assert body["nodes"], "a pipeline with no nodes deploys to an empty state machine"

    def test_the_manifest_agrees_with_where_it_sits_on_disk(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        manifest = _manifest_text(template_id, version)
        assert f"standalone_resource_id: {template_id}" in manifest
        assert f'declared_version: "{version}"' in manifest
        assert "path: body.json" in manifest
        assert f"{template_id}/{version}" in manifest, "spec.source.repo_path is stale"

    def test_it_is_not_auto_hydrated(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """ "No face template goes on that list." Deploying Media Lake must ship these
        without starting them — analysing a library's faces is a decision somebody makes,
        not a side effect of an upgrade. The marker is also a publish gate, so its absence
        here and its absence from the CDK pin list have to agree."""
        manifest = _manifest_text(template_id, version)
        assert "hydration:" not in manifest

    def test_every_node_type_and_version_exists_on_disk(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        for node in _body(template_id, version)["nodes"]:
            path = _NODES / node["nodeType"] / node["version"] / "node-manifest.json"
            assert path.exists(), (
                f"{node['nodeType']}@{node['version']} is not in extensions/nodes — "
                "PIPE_014 at deploy"
            )

    def test_node_type_and_version_are_in_the_catalog(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        catalog = _catalog_node_ids()
        for node in _body(template_id, version)["nodes"]:
            assert node["nodeType"] in catalog, node["nodeType"]

    def test_category_and_execution_pattern_match_the_node_manifests(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """A mismatch makes the SFN generator emit the wrong state kind — a plain task
        where a task-token wait was intended never pauses, and the run continues before
        the job it was waiting for has finished."""
        for node in _body(template_id, version)["nodes"]:
            manifest = _node_manifest(node["nodeType"], node["version"])
            assert node["category"] == manifest["category"], node["instanceId"]
            # manual-trigger is declared `eventbridge` in its manifest but rides as
            # `lambda` in every shipped template: triggers are filtered out of the state
            # graph entirely, so the value is inert there.
            if manifest["category"] != "trigger":
                assert node["executionPattern"] == manifest["execution_pattern"], node["instanceId"]

    def test_one_version_per_node_type(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """Mixing versions of one node type in a single pipeline is rejected outright at
        deploy (PIPE_MIXED_NODE_VERSIONS), so such a template imports but cannot
        deploy."""
        seen: dict[str, str] = {}
        for node in _body(template_id, version)["nodes"]:
            pinned = seen.setdefault(node["nodeType"], node["version"])
            assert pinned == node["version"], (
                f"{node['nodeType']} is pinned to both {pinned} and {node['version']}"
            )

    def test_instance_ids_and_aliases_are_unique(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        body = _body(template_id, version)
        ids = [n["instanceId"] for n in body["nodes"]]
        aliases = [n["alias"] for n in body["nodes"]]
        assert len(ids) == len(set(ids))
        # Aliases become Step Functions state names, so a duplicate is a hard
        # CreateStateMachine failure at deploy. They are also what
        # {{nodes.<alias>.output.*}} resolves against.
        assert len(aliases) == len(set(aliases))

    def test_the_graph_passes_the_real_deploy_validator(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """The whole point of the file: PIPE_007 / 009 / 010 / 011 / 014 against the
        shipped node manifests, not against a restatement of them."""
        body = _body(template_id, version)
        nodes, edges = _configs(body)
        result = validate_pipeline_configuration(
            nodes,
            edges,
            template_id,
            node_definitions=_node_definitions(body),
            known_node_types=_catalog_node_ids(),
        )
        assert result.is_valid, [f"{e.code}: {e.message}" for e in result.errors]

    def test_every_node_configuration_key_is_a_field_on_its_node(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """A key the node does not declare is silently ignored at run time, so a
        misspelled ``framesArtifact`` reads as "not supplied" and the step falls back to
        a default that is wrong rather than failing."""
        for node in _body(template_id, version)["nodes"]:
            manifest = _node_manifest(node["nodeType"], node["version"])
            # Trigger configuration is consumed by the pipeline compiler (EventBridge
            # rule generation, the canvas trigger form) rather than by a node handler,
            # and manual-trigger's shipped config_schema models only `payload` while
            # every shipped template also sets `accepts` / `trigger_form`. So the schema is not the authority here and checking
            # against it would fail every pipeline in the repo.
            if manifest["category"] == "trigger":
                continue
            properties = config_schema_of(manifest).get("properties") or {}
            if not properties:
                continue
            for key in node.get("configuration") or {}:
                if key == "label":  # editor-only, never in a node schema
                    continue
                assert key in properties, (
                    f"'{key}' is not a field on {node['nodeType']} ({node['instanceId']})"
                )

    def test_required_node_config_is_supplied(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        for node in _body(template_id, version)["nodes"]:
            manifest = _node_manifest(node["nodeType"], node["version"])
            required = config_schema_of(manifest).get("required") or []
            configuration = node.get("configuration") or {}
            for key in required:
                assert key in configuration, (
                    f"{node['nodeType']} requires '{key}' and {node['instanceId']} does not set it"
                )

    def test_enum_valued_config_is_inside_its_enum(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """Enum fields are the ones a template gets wrong invisibly — a value outside the
        set is not rejected by the graph validator, only by the node at run time."""
        for node in _body(template_id, version)["nodes"]:
            manifest = _node_manifest(node["nodeType"], node["version"])
            properties = config_schema_of(manifest).get("properties") or {}
            for key, value in (node.get("configuration") or {}).items():
                spec = properties.get(key)
                if not isinstance(spec, dict) or "enum" not in spec:
                    continue
                if isinstance(value, str) and value.startswith("${"):
                    continue  # an import-time variable; checked against the enum below
                assert value in spec["enum"], f"{key}={value!r} not in {spec['enum']}"

    def test_the_display_name_default_is_a_name_the_route_accepts(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """``POST /pipelines`` accepts only ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``, so a space in
        the default is PIPE_004 — and because a published release is immutable, fixing one
        costs a version rather than an edit."""
        import re

        manifest = _manifest_text(template_id, version)
        assert "substitute_into: display_name" in manifest
        match = re.search(r"substitute_into: display_name.*?default: (\S+)", manifest, re.S)
        assert match, "the display-name variable has no default"
        default = match.group(1)
        assert re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", default), default
        assert 1 <= len(default) <= 128

    def test_every_body_variable_is_declared_and_every_declared_one_is_used(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """Both directions, because the publish gate checks both: an undeclared
        ``${...}`` is TEMPLATE-004 at publish, and a declared ``substitute_into: body``
        variable nobody references is refused as dead — which is how ``min_appearances``
        was caught before it shipped as a knob that changed nothing."""
        import re

        body_text = (_template_dir(template_id, version) / "body.json").read_text()
        referenced = set(re.findall(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}", body_text))

        manifest = _manifest_text(template_id, version)
        declared = set(re.findall(r"^    - name: ([a-z][a-z0-9_]*)$", manifest, re.M))
        display_only = set(
            re.findall(
                r"- name: ([a-z][a-z0-9_]*)\n(?:(?!    - name:).*\n)*?      substitute_into: display_name",
                manifest,
            )
        )

        assert referenced <= declared, f"undeclared: {sorted(referenced - declared)}"
        assert (declared - display_only) <= referenced, (
            f"declared but unused: {sorted((declared - display_only) - referenced)}"
        )

    def test_the_collection_boundary_is_structural(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """The first person-identity capability reads no persistent face collection, and that is true by
        CONSTRUCTION rather than by a flag: tenant-collection search lives in nodes the
        appearance pipelines do not contain. A flag could be flipped; an absent node
        cannot."""
        node_types = {n["nodeType"] for n in _body(template_id, version)["nodes"]}
        present = node_types & COLLECTION_NODES
        if reads_collection:
            # At least one, not all of them: the review-gated pipeline searches the
            # collection (face-suggest) and has no face-resolve at all, because nothing
            # there resolves an identity without a person.
            assert present, "an identity pipeline must search the tenant collection"
            assert present <= COLLECTION_NODES, sorted(present)
            assert "face-suggest" in present
        else:
            assert not present, (
                f"{sorted(present)} reads or writes the persistent tenant collection, "
                "which capability 1 must not do"
            )

    def test_the_appearances_lane_is_written_from_an_artifact_reference(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """The bulk path: a two-hour broadcast's face detections cannot cross a Step
        Functions payload at all, so the rows arrive as a checksummed artifact reference
        rather than an inline list."""
        body = _body(template_id, version)
        writer = next(n for n in body["nodes"] if n["nodeType"] == "update-asset-metadata")
        configuration = writer["configuration"]
        # The pinned writer must accept the artifact reference at all.
        writer_manifest = _node_manifest(writer["nodeType"], writer["version"])
        assert "itemsSourceUri" in config_schema_of(writer_manifest)["properties"], writer[
            "version"
        ]
        assert configuration["grain"] == "segments"
        assert configuration["segmentsNamespace"] == "appearances.people"
        # An artifact reference, from whichever node produced the final rows: the
        # appearance pipelines write face-name's rows directly, while the identity
        # pipelines write the JOINED rows (appearance-identify's), because a lane without
        # personId is the one thing appearances.people exists to carry.
        assert configuration["itemsSourceUri"].endswith(".uri}}"), configuration["itemsSourceUri"]
        assert configuration["itemsSourceUri"].startswith("{{nodes."), configuration[
            "itemsSourceUri"
        ]
        assert "itemsSourcePath" not in configuration, (
            "itemsSourcePath and itemsSourceUri are exactly-one-of; both configured is a "
            "hard failure at run time"
        )
        # An asset with nobody in it is a legitimate outcome — a landscape shot writes a
        # zero-item artifact and must not fail the run.
        assert configuration["skipIfEmpty"] is True

    def test_every_node_output_reference_names_a_real_alias_and_key(
        self, template_id: str, version: str, reads_collection: bool
    ) -> None:
        """An unresolved ``{{nodes...}}`` reference is substituted as the LITERAL
        placeholder string — never dropped, never null — so a misspelled alias makes a
        node read the text ``"{{nodes.face_plan.output.frames}}"`` as its artifact URI."""
        import re

        body = _body(template_id, version)
        aliases = {n["alias"] for n in body["nodes"]}
        body_text = (_template_dir(template_id, version) / "body.json").read_text()
        for alias, path in re.findall(
            r"\{\{nodes\.([a-zA-Z0-9_]+)\.output\.([a-zA-Z0-9_.]+)\}\}", body_text
        ):
            assert alias in aliases, f"{alias} is not an alias in this pipeline"
            assert path, "an empty output path resolves to the whole envelope"


class TestTheFanOutIsChunkedTheWayTheNodesNeed:
    """``map-items`` is the only legal path between the plan and detect steps, and the
    chunk size is not a preference."""

    @pytest.mark.parametrize(("template_id", "version"), [(t, v) for t, v, _ in TEMPLATES])
    def test_the_window_fan_out_gives_each_invocation_exactly_one_window(
        self, template_id: str, version: str
    ) -> None:
        """face-detect packs ONE window into a grid, retries truncation at half density
        within it, and keys its artifact on the window index. A chunk of three would have
        two windows silently dropped, and the missing detections read downstream as an
        asset with fewer people in it — so the node refuses a larger chunk, and this
        asserts the template never asks for one."""
        body = _body(template_id, version)
        fan_out = _node(body, "n_windows")
        assert fan_out["nodeType"] == "map-items"
        assert fan_out["configuration"]["items_path"] == "windows"
        assert fan_out["configuration"]["chunking"] == {"strategy": "size", "chunk_size": 1}
        assert fan_out["configuration"]["processor"]["node_instance_id"] == "n_detect"
        assert _node(body, "n_detect")["nodeType"] == "face-detect"

    @pytest.mark.parametrize(("template_id", "version"), [(t, v) for t, v, _ in TEMPLATES])
    def test_the_detect_step_is_a_map_processor_and_has_no_inbound_edge(
        self, template_id: str, version: str
    ) -> None:
        """The processor sits on the canvas unconnected BY DESIGN — the compiled Map
        chain feeds it one immutable chunk document per iteration. An edge into it would
        also make it run once outside the Map."""
        body = _body(template_id, version)
        targets = {e["target"] for e in body["edges"]}
        sources = {e["source"] for e in body["edges"]}
        assert "n_detect" not in targets
        assert "n_detect" not in sources

    @pytest.mark.parametrize(("template_id", "version"), [(t, v) for t, v, _ in TEMPLATES])
    def test_the_plan_reaches_the_detect_step_only_through_the_map(
        self, template_id: str, version: str
    ) -> None:
        """``face-plan`` emits a probe PLAN and ``face-detect`` accepts a probe WINDOW —
        deliberately different connection types, unknown to the supertype map, so the only
        legal path between them is a node that accepts ``any``. A direct edge is PIPE_007,
        and widening the detect step's input type to allow it would remove the check for
        every pipeline."""
        body = _body(template_id, version)
        plan_edges = [e for e in body["edges"] if e["source"] == "n_plan"]
        assert len(plan_edges) == 1
        assert plan_edges[0]["target"] == "n_windows"
        assert plan_edges[0]["sourceHandle"] == "probe_plan"
        assert plan_edges[0]["targetHandle"] == "input"

    @pytest.mark.parametrize(("template_id", "version"), [(t, v) for t, v, _ in TEMPLATES])
    def test_the_track_step_reads_the_map_manifest(self, template_id: str, version: str) -> None:
        """``map-items`` keeps per-chunk outputs OUT of its own output on purpose — a Map
        result that accumulated a broadcast's detections inline is the thing the artifact
        contract exists to prevent — so the manifest is the only way to reach each
        window's detect reference. The manifest URI rides the edge; nothing needs
        configuring, and this asserts the edge that carries it exists."""
        body = _body(template_id, version)
        edge = next(e for e in body["edges"] if e["target"] == "n_track")
        assert edge["source"] == "n_windows"
        assert edge["sourceHandle"] == "output"
        assert edge["targetHandle"] == "window_results"

    def test_the_identity_resolution_fan_out_is_chunked_over_cluster_groups(self) -> None:
        """face-resolve runs at API_PARALLEL — 35 SECONDS — and each cluster is up to four
        sequential API round-trips plus an IndexFaces. A broadcast hour's 15–40 clusters
        unchunked is ~160 calls, which does not fit; and a node that times out part way
        through minting identities is the worst available failure shape."""
        body = _body("person-identity-pipeline", "1.0.0")
        fan_out = _node(body, "n_resolve_chunks")
        assert fan_out["nodeType"] == "map-items"
        assert fan_out["configuration"]["items_path"] == "resolve_chunks"
        assert fan_out["configuration"]["chunking"] == {"strategy": "size", "chunk_size": 1}
        assert fan_out["configuration"]["processor"]["node_instance_id"] == "n_resolve"
        assert _node(body, "n_resolve")["nodeType"] == "face-resolve"
        # Pinned, not exposed: this multiplies concurrent write pressure on the shared
        # REST API and on IndexFaces, and the work behind it is bounded anyway.
        assert isinstance(fan_out["configuration"]["max_concurrency"], int)

    def test_the_resolve_plan_is_produced_by_the_suggest_step(self) -> None:
        """``resolve_chunks`` has to come from the node that knows both which clusters
        could resolve and what the candidate artifact is. face-resolve cannot derive it:
        reading the artifact to decide how to chunk reading the artifact is the work it
        was chunked to avoid."""
        manifest = _node_manifest("face-suggest", "1.0.0")
        described = manifest["connections"]["outputs"][0]["description"]
        assert "resolve_chunks" in described
        assert "clustersPerResolveChunk" in config_schema_of(manifest)["properties"]


class TestEveryCandidateIsReviewed:
    """The blocking review is fanned over every candidate rather than only the first. An
    inline Map supports `.waitForTaskToken`, so nothing in Step Functions limits it to one.
    """

    REVIEW = "person-identity-review-pipeline"

    def test_the_review_is_fanned_out_over_the_candidate_plan(self) -> None:
        body = _body(self.REVIEW, "1.0.0")
        fan_out = _node(body, "n_review_candidates")
        assert fan_out["nodeType"] == "map-items"
        assert fan_out["configuration"]["items_path"] == "review_chunks"
        assert fan_out["configuration"]["processor"]["node_instance_id"] == "n_identity_review"
        assert fan_out["configuration"]["reduce"] == {"strategy": "manifest"}

    def test_each_iteration_reviews_exactly_one_person(self) -> None:
        """A review asks about ONE identity and `.waitForTaskToken` hands one token per
        invocation, so a chunk of two could only open one review and would silently abandon
        the other. `face-suggest` plans `review_chunks` one cluster per descriptor for the
        same reason, and this asserts the template does not undo that."""
        fan_out = _node(_body(self.REVIEW, "1.0.0"), "n_review_candidates")
        assert fan_out["configuration"]["chunking"] == {"strategy": "size", "chunk_size": 1}

    def test_the_review_processor_has_no_edge(self) -> None:
        """The compiled Map feeds the processor one chunk document per iteration. An edge
        would also make it run once outside the Map — i.e. open one extra review nobody
        planned."""
        body = _body(self.REVIEW, "1.0.0")
        assert "n_identity_review" not in {e["target"] for e in body["edges"]}
        assert "n_identity_review" not in {e["source"] for e in body["edges"]}

    def test_the_suggest_step_reaches_the_review_only_through_the_map(self) -> None:
        body = _body(self.REVIEW, "1.0.0")
        edges = [e for e in body["edges"] if e["source"] == "n_suggest"]
        assert [e["target"] for e in edges] == ["n_review_candidates"]
        assert edges[0]["sourceHandle"] == "candidates"
        assert edges[0]["targetHandle"] == "input"

    def test_the_applier_folds_every_decision_from_the_manifest(self) -> None:
        """`map-items` takes ONE processor and a second Map cannot iterate the first's
        results, so the applier folds. Same idiom as `appearance-identify` and
        `shot-detect`."""
        body = _body(self.REVIEW, "1.0.0")
        config = _node(body, "n_identity_apply")["configuration"]
        assert config["mapManifestUri"] == "{{nodes.review_candidates.output.manifest_uri}}"
        edge = next(e for e in body["edges"] if e["target"] == "n_identity_apply")
        assert edge["source"] == "n_review_candidates"
        assert edge["sourceHandle"] == "output"

    def test_the_applier_is_told_when_the_fan_out_iterated_nothing(self) -> None:
        """NOT redundant with the manifest URI. `map-items` short-circuits an empty item
        list BEFORE writing a manifest and returns an EMPTY URI with `empty: true`. Without
        this second wire the empty string is indistinguishable from the single-review
        wiring, and an asset in which nobody needed naming — a landscape shot, faces that
        all appeared once — fails for carrying no decision."""
        config = _node(_body(self.REVIEW, "1.0.0"), "n_identity_apply")["configuration"]
        assert config["mapEmpty"] == "{{nodes.review_candidates.output.empty}}"

    def test_the_map_does_not_require_a_minimum_item_count(self) -> None:
        """`min_items` would turn the legitimate empty plan into a failed run."""
        fan_out = _node(_body(self.REVIEW, "1.0.0"), "n_review_candidates")
        assert "min_items" not in fan_out["configuration"]

    def test_the_blocking_fan_out_is_proved_against_the_history_quota(self) -> None:
        """A BLOCKING iteration costs more history than a Lambda one, so "under the default
        cap" is not evidence on its own. The declared maximum must fit the validated
        ceiling, charged at the blocking rate."""
        from domain.map_config import validate_history_budget

        ceiling = _variable_bound(self.REVIEW, "1.0.0", "max_reviews_per_run", "maximum")
        validate_history_budget(int(ceiling), blocking=True)

    def test_the_state_outlives_the_review_by_construction(self) -> None:
        """There is only ONE clock to configure here, and that is correct rather than
        incomplete.

        A `human_approval` node compiles to the generator's APPROVAL state, which sets **no**
        `TimeoutSeconds`. The Review Service's per-review Scheduler is the primary timeout,
        and the compiler derives a Step Functions HEARTBEAT of `SLA + 1 hour` from
        `timeoutHours` as the safety net for a callback that never arrives. So the ordering
        that matters — the waiting state outliving the review — holds by construction, and a
        second timeout field on the node would be dead config.

        An earlier revision of this work added exactly that dead field, believing the
        compiler's 6-hour `timeout_seconds` default applied. It does not: that default belongs
        to the TASK-TOKEN state kind, which serves `wait-for-async-job` and agent nodes. This
        test pins the real mechanism so the mistake is not repeated.
        """
        from domain.models import NodeConfig
        from infra import sfn_generator as gen

        review = _node(_body(self.REVIEW, "1.0.0"), "n_identity_review")
        sla_hours = _variable_bound(self.REVIEW, "1.0.0", "review_timeout_hours", "default")
        node = NodeConfig(
            id=review["instanceId"],
            instance_id=review["instanceId"],
            node_id=review["nodeType"],
            node_type=review["nodeType"],
            alias=review["alias"],
            category=review["category"],
            execution_pattern=review["executionPattern"],
            configuration=dict(review["configuration"]) | {"timeoutHours": sla_hours},
            version=review["version"],
        )

        assert gen._state_kind(node) == "approval"
        heartbeat = gen.SfnDefinitionGenerator._approval_heartbeat_seconds(node)
        assert heartbeat == int((sla_hours + 1) * 3600)
        assert heartbeat > sla_hours * 3600
        assert review["configuration"]["timeoutAction"] == "fail"

    def test_the_review_node_carries_no_dead_timeout_field(self) -> None:
        """`timeout_seconds` is never read for an approval state. Declaring it would put a
        knob on the canvas that changes nothing — worse than absent, because an author would
        reasonably believe they had extended the wait."""
        config = _node(_body(self.REVIEW, "1.0.0"), "n_identity_review")["configuration"]
        assert "timeout_seconds" not in config
        manifest = _node_manifest("identity-review", "1.0.0")
        assert "timeout_seconds" not in config_schema_of(manifest)["properties"]
        assert {f["name"] for f in manifest["parameters"]}.isdisjoint({"timeout_seconds"})

    def test_the_review_processor_is_map_eligible_on_its_own_manifest(self) -> None:
        """Eligibility is fail-closed on the NODE manifest: an undeclared `write_scope`
        defaults to `shared_resource` and is rejected. The review only qualifies because it
        declares `read_only` — it reads the candidate artifact and writes through the Review
        Service, not into a shared artifact two iterations could race on."""
        from domain.map_config import validate_processor_eligibility

        manifest = _node_manifest("identity-review", "1.0.0")
        assert manifest["execution_pattern"] == "human_approval"
        assert manifest["write_scope"] == "read_only"
        assert manifest.get("map_compatible") is not False
        validate_processor_eligibility(manifest, node_type="identity-review")

    def test_the_reviewer_queue_has_its_own_concurrency_knob(self) -> None:
        """Separate from `max_concurrency`, which governs DETECTION. What this saturates is
        a queue of people, and every open review holds a suspended task token."""
        fan_out = _node(_body(self.REVIEW, "1.0.0"), "n_review_candidates")
        assert fan_out["configuration"]["max_concurrency"] == "${review_concurrency}"
        assert fan_out["configuration"]["max_iterations"] == "${max_reviews_per_run}"


class TestTheSamplingIntervalCannotDrift:
    @pytest.mark.parametrize(
        ("template_id", "version"),
        [
            ("face-appearances-video-pipeline", "1.0.0"),
            ("person-identity-pipeline", "1.0.0"),
            ("person-identity-review-pipeline", "1.0.0"),
        ],
    )
    def test_the_rate_is_stated_once_and_every_consumer_reads_the_plans_interval(
        self, template_id: str, version: str
    ) -> None:
        """If the sampling rate and the interval the consumers assume disagree, every
        appearance is placed at the wrong second by an offset that GROWS along the
        timeline — and nothing errors, because each value is individually legal. So the
        rate is configured on ``frame-extract-plan`` alone, and the plan, tracking and
        naming steps all read the interval it publishes."""
        body = _body(template_id, version)

        assert _node(body, "n_extract_plan")["nodeType"] == "frame-extract-plan"
        assert _node(body, "n_extract_plan")["configuration"]["fps"] == "${frame_fps}"
        published = "{{nodes.extract_plan.output.frame_interval_seconds}}"
        for consumer in ("n_plan", "n_track", "n_name"):
            assert _node(body, consumer)["configuration"]["frameIntervalSec"] == published, consumer
        assert "${frame_fps}" not in json.dumps(
            [n["configuration"] for n in body["nodes"] if n["instanceId"] != "n_extract_plan"]
        ), "a second consumer of the raw rate can drift from the published interval"


class TestTheStillPathIsAOneFrameTimeline:
    def test_the_plan_step_is_given_the_proxy_uri_outright(self) -> None:
        """A photograph's key carries no frame number, so the prefix listing cannot see it
        at all — ``_FRAME_PATTERN`` requires four digits before the extension. Naming the
        object is the only expression of a frame set S3 cannot be asked to enumerate."""
        body = _body("face-appearances-image-pipeline", "1.0.0")
        plan = _node(body, "n_plan")["configuration"]
        assert plan["frameUris"] == ["{{nodes.image_proxy.output.proxy.uri}}"]
        assert "framesPrefix" not in plan
        assert plan["framesPerWindow"] == 1

    def test_it_reads_the_proxy_rather_than_the_original(self) -> None:
        """Rekognition accepts JPEG and PNG only, and a source still may be an EXR, a DPX
        or a camera raw. The proxy is what makes the format question already answered by
        the time a face node sees the picture — and it caps a 100-megapixel original at a
        size the detect step can decode."""
        body = _body("face-appearances-image-pipeline", "1.0.0")
        proxy = _node(body, "n_proxy")
        assert proxy["nodeType"] == "image-proxy"
        edge = next(e for e in body["edges"] if e["target"] == "n_plan")
        assert edge["source"] == "n_proxy"
        assert edge["sourceHandle"] == "proxy"

    def test_the_vote_thresholds_are_lowered_to_one_datapoint(self) -> None:
        """A still HAS one datapoint. Left at the video defaults of ten the celebrity vote
        could never decide anything on an image, and the lane would ship unlabelled with
        no error to explain why."""
        name = _node(_body("face-appearances-image-pipeline", "1.0.0"), "n_name")
        assert name["configuration"]["voteFrames"] == 1
        assert name["configuration"]["voteMinDatapoints"] == 1

    def test_there_is_no_sampling_interval_variable(self) -> None:
        """There is no sampling on a still, so declaring one would be a dead variable —
        which the publish gate rejects."""
        manifest = _manifest_text("face-appearances-image-pipeline", "1.0.0")
        assert "name: frame_interval_sec" not in manifest


class TestTheIdentityPipelinesPolicySurface:
    def test_review_mode_offers_only_the_modes_the_nodes_implement(self) -> None:
        """The design defines three policies; this version ships two. ``required`` needs a step
        that creates a TYPED identity.naming review per cluster and a post-review step
        that applies the returned decision, and neither exists — ``face-resolve`` refuses
        to run under ``required`` by design, so offering it would let an importer select a
        mode under which the pipeline deploys, runs, and identifies nobody with no error
        naming the reason."""
        manifest = _manifest_text("person-identity-pipeline", "1.0.0")
        block = manifest.split("- name: review_mode", 1)[1].split("- name:", 1)[0]
        assert "- confidence" in block
        assert '- "off"' in block
        assert "- required" not in block

    def test_the_review_mode_values_are_ones_the_suggest_node_accepts(self) -> None:
        """The template's enum and the node's enum are two files that have to agree; a
        value outside the node's set is not caught by the graph validator."""
        manifest = _manifest_text("person-identity-pipeline", "1.0.0")
        block = manifest.split("- name: review_mode", 1)[1].split("- name:", 1)[0]
        offered = {
            line.strip().lstrip("- ").strip('"')
            for line in block.splitlines()
            if line.strip().startswith("- ")
        }
        node_enum = set(
            config_schema_of(_node_manifest("face-suggest", "1.0.0"))["properties"]["reviewMode"][
                "enum"
            ]
        )
        resolve_enum = set(
            config_schema_of(_node_manifest("face-resolve", "1.0.0"))["properties"]["reviewMode"][
                "enum"
            ]
        )
        assert offered <= node_enum, sorted(offered - node_enum)
        assert offered <= resolve_enum, sorted(offered - resolve_enum)

    def test_the_auto_accept_floor_in_the_form_matches_the_deploy_gate(self) -> None:
        """Two enforcement points, and neither is the only one: the form hint stops an
        importer typing 80, and ``PIPE_IDENTITY_AUTO_ACCEPT_INVALID`` stops the deploy if
        one arrives by another route. Exposing the knob is safe precisely because it can
        only be made stricter."""
        import re

        from domain.identity_gates import IDENTITY_AUTO_ACCEPT_FLOOR

        manifest = _manifest_text("person-identity-pipeline", "1.0.0")
        block = manifest.split("- name: identity_auto_accept", 1)[1]
        minimum = re.search(r"minimum: (\d+)", block)
        assert minimum, "identity_auto_accept declares no minimum"
        assert float(minimum.group(1)) == IDENTITY_AUTO_ACCEPT_FLOOR

    def test_the_review_floor_is_not_a_variable(self) -> None:
        """Lowering it does not create risk — it creates review volume — and an importer
        who wants less of that should raise ``identity_auto_accept``, which is offered."""
        manifest = _manifest_text("person-identity-pipeline", "1.0.0")
        assert "identity_review_floor" not in manifest

    def test_no_variable_can_reach_the_measured_fairness_thresholds(self) -> None:
        """The fairness finding: absolute sharpness and brightness floors were REMOVED after
        measurement on a two-hour broadcast where the sharpness floor rejected 86.8% of
        faces and the brightness ceiling 47%, "including 98–100% of the lightest-lit
        people's faces while passing 89% of a dark-skinned anchor's". Ranking within the
        asset is what removes that measured bias; a variable that let an absolute floor
        back in would be a fairness regression an importer could not foresee.

        Scoped to the VARIABLES section and the body, not the whole manifest — the prose
        above the manifest names these thresholds precisely because they must not become
        knobs, and a naive grep would fail on its own explanation."""
        for template_id, version, _ in TEMPLATES:
            variables = _manifest_text(template_id, version).split("variables:", 1)[-1]
            body_text = (_template_dir(template_id, version) / "body.json").read_text()
            for forbidden in ("sharpness", "brightness", "searchThreshold", "poseMax"):
                assert forbidden not in variables, f"{template_id}: {forbidden}"
                assert forbidden not in body_text, f"{template_id}: {forbidden}"

    def test_there_is_no_face_storage_variable(self) -> None:
        """Whether a face vector is stored is ``faces.enrollment_enabled`` in deploy
        configuration and nothing a template can influence. A variable here would
        make a governance decision look like a form field."""
        for template_id, version, _ in TEMPLATES:
            manifest = _manifest_text(template_id, version)
            assert "enrollment" not in manifest.split("variables:", 1)[-1]

    def test_the_lane_write_is_downstream_of_identity_resolution(self) -> None:
        """REVERSED from the first shipped version, deliberately.

        That version wrote the lane on its own branch off ``face-name``, reasoning that a
        Rekognition throttle should not cost the appearances too. The reasoning was sound
        about failure and wrong about repair: the appearances it preserved carried NO
        ``personId``, nothing ever goes back to fill one in, and the lane looked complete
        while permanently missing the identities. A run you can re-drive beats a lane you
        cannot fix.

        So the writer now consumes ``appearance-identify``'s joined rows, and
        ``appearance-identify`` is tolerant in the direction that matters: an empty overlay
        set is a legitimate outcome, so an asset in which nobody was identified still
        publishes its appearances."""
        body = _body("person-identity-pipeline", "1.0.0")
        writer_inputs = {e["source"] for e in body["edges"] if e["target"] == "n_write_appearances"}
        assert writer_inputs == {"n_identify"}, sorted(writer_inputs)

        identify_inputs = {e["source"] for e in body["edges"] if e["target"] == "n_identify"}
        # Both halves of the join: the rows, and the bindings.
        assert identify_inputs == {"n_name", "n_resolve_chunks"}, sorted(identify_inputs)

        # The writer is still terminal: nothing downstream depends on it.
        assert not [e for e in body["edges"] if e["source"] == "n_write_appearances"]

    def test_the_lane_carries_the_resolved_person_id(self) -> None:
        """The end-to-end property this whole feature exists for, asserted at the
        wiring level because it was silently absent in the first shipped version: the
        overlay artifact was produced by the resolvers and consumed by nobody."""
        for template in ("person-identity-pipeline", "person-identity-review-pipeline"):
            body = _body(template, "1.0.0")
            identify = next(n for n in body["nodes"] if n["nodeType"] == "appearance-identify")
            configuration = identify["configuration"]
            assert configuration["appearancesArtifact"].startswith("{{nodes.face_name.output")
            # An overlay source, by whichever route this pipeline's resolution produces one.
            assert "mapManifestUri" in configuration or "identityOverlay" in configuration, sorted(
                configuration
            )
            writer = next(n for n in body["nodes"] if n["nodeType"] == "update-asset-metadata")
            assert writer["configuration"]["itemsSourceUri"].startswith(
                "{{nodes.appearance_identify.output"
            )


class TestThePackage:
    def _manifest(self) -> str:
        return (_PACKAGES / PACKAGE_ID / PACKAGE_VERSION / "manifest.yaml").read_text()

    def test_the_package_ships_and_names_itself(self) -> None:
        manifest = self._manifest()
        assert f"package_id: {PACKAGE_ID}" in manifest
        assert "kind: TemplatePackage" in manifest
        assert f"{PACKAGE_ID}/{PACKAGE_VERSION}" in manifest

    def test_it_embeds_no_bodies(self) -> None:
        """A package references standalone resources by ref and range; it never carries a
        second copy of a body that could drift from the one that publishes."""
        files = sorted(p.name for p in (_PACKAGES / PACKAGE_ID / PACKAGE_VERSION).iterdir())
        assert files == ["manifest.yaml", "release.yaml"]  # the release record (R2) is not a body

    def test_every_referenced_resource_ships_at_a_satisfying_version(self) -> None:
        import re

        manifest = self._manifest()
        refs = re.findall(r"resource_ref: (\S+)\n      version_range: \"(\S+)\"", manifest)
        assert len(refs) == len(PACKAGE_RESOURCES), refs
        shipped = dict(PACKAGE_RESOURCES)
        for resource_ref, version_range in refs:
            assert resource_ref in shipped, resource_ref
            assert (_PIPELINES / resource_ref / shipped[resource_ref]).is_dir()
            # A caret range; a stricter satisfaction check belongs to the publisher.
            assert version_range.startswith("^"), version_range

    def test_it_is_not_auto_hydrated(self) -> None:
        assert "hydration:" not in self._manifest()

    def test_it_declares_no_integration_bindings(self) -> None:
        """Rekognition is reached with the deployment's own IAM role, so there is no
        third-party credential to store and nothing for an activation gate to wait on."""
        manifest = self._manifest()
        assert "activation: none" in manifest
        assert "integration_bindings" not in manifest

    def test_it_carries_pipelines_only(self) -> None:
        """The system seeder owns every person-identity schema, unconditionally within its config
        gate. Putting them here too would split system-schema ownership between a
        tenant-importable package and the platform seeder — two writers, no precedence
        model."""
        import re

        kinds = set(re.findall(r"^      kind: (\S+)$", self._manifest(), re.M))
        assert kinds == {"pipeline"}, kinds

    def test_every_node_the_templates_use_is_declared_as_a_requirement(self) -> None:
        """The eligibility check against PLATFORM_CAPABILITIES covers DOMAINS, not node
        versions, so this is the only place the node dependency can be stated — and it is
        what turns "this deployment does not have these nodes" into an import failure with
        a name in it rather than a PIPE_014 at deploy that names a node type and not the
        package that wanted it."""
        import re

        declared = set(re.findall(r"^      node_type: (\S+)$", self._manifest(), re.M))
        used: set[str] = set()
        for template_id, version, _ in TEMPLATES:
            used |= {n["nodeType"] for n in _body(template_id, version)["nodes"]}
        # manual-trigger is filtered out of the state graph entirely and every deployment
        # has it; the rest must be named.
        assert (used - {"manual-trigger"}) <= declared, sorted(
            (used - {"manual-trigger"}) - declared
        )

    def test_no_requirement_names_a_node_no_template_uses(self) -> None:
        """A stale requirement blocks an import for a node nothing needs."""
        import re

        declared = set(re.findall(r"^      node_type: (\S+)$", self._manifest(), re.M))
        used: set[str] = set()
        for template_id, version, _ in TEMPLATES:
            used |= {n["nodeType"] for n in _body(template_id, version)["nodes"]}
        assert declared <= used, sorted(declared - used)

    def test_the_display_name_variables_are_distinct_across_the_package(self) -> None:
        """Variables are PACKAGE-scoped at import: one value per NAME across every
        resource. Three pipelines all declaring ``pipeline_name`` would resolve to one
        value — the first would be created under it and the other two would fail PIPE_003
        duplicate-name. That is not hypothetical; the Marengo suite hit it on its first
        live package import, which is why the convention is a per-resource suffix."""
        import re

        names: list[str] = []
        for template_id, version in PACKAGE_RESOURCES:
            manifest = _manifest_text(template_id, version)
            match = re.search(
                r"- name: ([a-z][a-z0-9_]*)\n(?:(?!    - name:).*\n)*?      substitute_into: display_name",
                manifest,
            )
            assert match, f"{template_id} declares no display-name variable"
            names.append(match.group(1))

        assert len(set(names)) == len(names), names
        assert "pipeline_name" not in names, (
            "the bare name is the one that collides across a package"
        )
        for name in names:
            assert name.endswith("_pipeline_name"), name

    def test_the_metadata_writer_requirement_admits_a_writer_that_takes_an_artifact(
        self,
    ) -> None:
        """These graphs hand the writer an ``itemsSourceUri``. The requirement's range must
        admit a shipped writer version that declares that field, or the package imports
        onto a deployment whose writer cannot run its graphs."""
        import re

        manifest = self._manifest()
        block = manifest.split("node_type: update-asset-metadata", 1)[1]
        version_range = re.search(
            r'version_range: "\^(\S+)"', block.split("logical_node_ref", 1)[0]
        )
        assert version_range, "update-asset-metadata requirement declares no caret range"
        floor = version_range.group(1)
        writer = _node_manifest("update-asset-metadata", floor)
        assert "itemsSourceUri" in config_schema_of(writer)["properties"]


class TestTheReCheckUsesTheSearchsAcceptBar:
    """``face-resolve``'s pre-mint re-check (under the tenant's mint lease) decides whether
    a concurrent run already enrolled this person. Left unset, it uses the node default
    (99) while ``face-suggest`` accepts at ``identity_auto_accept`` — a pipeline that
    lowered the bar could then mint a concurrent run's 95–99 match twice."""

    @staticmethod
    def _accept_bars(version: str) -> dict[str, Any]:
        body = _body("person-identity-pipeline", version)
        return {
            node["nodeType"]: (node.get("configuration") or {}).get("identityAutoAccept")
            for node in body["nodes"]
            if node["nodeType"] in ("face-suggest", "face-resolve")
        }

    def test_both_nodes_read_the_one_variable(self) -> None:
        bars = self._accept_bars("1.0.0")
        assert bars == {
            "face-suggest": "${identity_auto_accept}",
            "face-resolve": "${identity_auto_accept}",
        }

    def test_the_latest_version_keeps_them_together(self) -> None:
        """A later version that drops the wiring from one node reopens the gap."""
        versions = sorted(
            (
                path.name
                for path in (_PIPELINES / "person-identity-pipeline").iterdir()
                if path.is_dir()
            ),
            key=lambda v: tuple(int(part) for part in v.split(".")),
        )
        bars = self._accept_bars(versions[-1])
        assert bars["face-resolve"] == bars["face-suggest"] == "${identity_auto_accept}"
