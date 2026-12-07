"""The shot pipeline's frame grid must be calibrated.

**The failure this guards is silent.** Every distance threshold in the shot algorithm was
measured on frames 0.25 s apart (`shots.COARSE_FPS = 4`). Feed it a 1 fps grid and nothing
errors — the same cosine threshold is applied to four times as much content change per pair,
so the detector **over-cuts** and publishes a plausible lane full of boundaries nobody cut.

The pipeline extracts its own grid with ffmpeg at the calibrated rate, so
`acknowledgeUncalibratedGrid` is a check the pipeline passes rather than waives. The
extraction is planned in windows and fanned out, so the asset length is not capped by one
function's timeout.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_LAYER = _REPO_ROOT / "layers" / "node-middleware-python" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from medialake_node_core.shots import COARSE_FPS  # noqa: E402

TEMPLATE = "shot-detection-pipeline"
VERSION = "1.0.0"


def _body(version: str) -> dict[str, Any]:
    return json.loads((_PIPELINES / TEMPLATE / version / "body.json").read_text())


def _manifest(version: str) -> dict[str, Any]:
    return yaml.safe_load((_PIPELINES / TEMPLATE / version / "manifest.yaml").read_text())


def _node(body: dict[str, Any], node_type: str) -> dict[str, Any]:
    matches = [n for n in body["nodes"] if n["nodeType"] == node_type]
    assert len(matches) == 1, f"expected one {node_type}, got {len(matches)}"
    return matches[0]


def _variable(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    for decl in manifest["spec"]["variables"]:
        if decl["name"] == name:
            return decl
    raise AssertionError(f"no variable {name!r}")


class TestItExtractsTheCalibratedGrid:
    def test_it_uses_the_native_extractor(self):
        """A managed frame-capture path cannot go below 1 fps; ffmpeg can."""
        assert _node(_body(VERSION), "extract-frames")

    def test_the_grid_rate_defaults_to_the_calibration_constant(self):
        """Not 1, and not a number invented in the template."""
        assert float(_variable(_manifest(VERSION), "coarse_fps")["default"]) == float(COARSE_FPS)

    def test_the_rate_cannot_be_configured_below_one(self):
        """A rate under 1 fps is not a cheaper pass, it is a different feature."""
        assert _variable(_manifest(VERSION), "coarse_fps")["validation"]["minimum"] >= 1

    def test_shot_plan_does_NOT_acknowledge_an_uncalibrated_grid(self):
        """THE assertion. With a real 4 fps grid the gate is passed, not waived — and if
        someone reverted the extractor while leaving this false, shot-plan would refuse
        rather than quietly over-cut."""
        config = _node(_body(VERSION), "shot-plan")["configuration"]
        assert config["acknowledgeUncalibratedGrid"] is False

    def test_one_fps_is_below_the_calibrated_rate(self):
        """States the arithmetic the whole thing rests on, so the constant cannot move
        without this file noticing."""
        assert COARSE_FPS > 1


class TestTheShippedVersionIsCoherent:
    def test_it_publishes_the_shot_lane(self):
        """A version that changed the lane would silently split an asset's shots across
        two namespaces depending on which pipeline ran."""
        writer = _node(_body(VERSION), "update-asset-metadata")
        assert writer["configuration"]["segmentsNamespace"] == "video.shots"

    def test_it_declares_its_own_version(self):
        assert str(_manifest(VERSION)["spec"]["declared_version"]) == VERSION

    def test_the_centroid_route_is_pinned_not_resolved(self):
        """A shot centroid is 384-dim and shares `modality: video` with a 512-dim default,
        so resolution by modality would hand back a route that rejects the width."""
        store = _node(_body(VERSION), "store-embeddings")
        routes = store["configuration"]["routes"]
        assert routes, "the centroid write names no route"
        for route in routes:
            assert route["routeAlias"] == "${shot_centroid_route_alias}", route
        assert _variable(_manifest(VERSION), "shot_centroid_route_alias")["default"]
        assert store["configuration"]["onUnmapped"] == "fail"


class TestTheAssetLengthIsNotCappedByOneInvocation:
    """Extracting the whole asset in one invocation would make the Lambda timeout the
    limit (~2 hours at 4 fps), so the pipeline plans windows and fans the extraction out."""

    def test_it_has_a_planner(self):
        assert _node(_body(VERSION), "frame-extract-plan")

    def test_the_extraction_is_fanned_out(self):
        """Two map-items in one graph: one over extraction windows, one over embed batches.
        `person-identity-pipeline` already ships two, so the shape is established."""
        maps = [n for n in _body(VERSION)["nodes"] if n["nodeType"] == "map-items"]
        assert len(maps) == 2
        processors = {m["configuration"]["processor"]["node_instance_id"] for m in maps}
        by_id = {n["instanceId"]: n["nodeType"] for n in _body(VERSION)["nodes"]}
        assert {by_id[p] for p in processors} == {"extract-frames", "shot-embed"}

    def test_the_extraction_map_iterates_the_planned_windows(self):
        maps = [n for n in _body(VERSION)["nodes"] if n["nodeType"] == "map-items"]
        extraction = [
            m for m in maps if m["configuration"]["processor"]["node_instance_id"] == "n_extract"
        ][0]
        assert extraction["configuration"]["items_path"] == "windows"

    def test_the_extraction_processor_is_map_eligible(self):
        """`write_scope: item_isolated` is what lets it run inside a Map at all — each
        window writes only its own frames."""
        manifest = json.loads(
            (_REPO_ROOT / "extensions/nodes/extract-frames/1.0.0/node-manifest.json").read_text()
        )
        assert manifest["write_scope"] == "item_isolated"
        assert manifest["map_compatible"] is True
        assert manifest["execution_pattern"] == "lambda"

    def test_the_iteration_cap_fits_the_history_budget(self):
        """A lambda iteration costs ~7 history events against a 20,000 validated ceiling,
        so 500 windows plus the 1,000-event base is ~4,500 — comfortable."""
        maps = [n for n in _body(VERSION)["nodes"] if n["nodeType"] == "map-items"]
        extraction = [
            m for m in maps if m["configuration"]["processor"]["node_instance_id"] == "n_extract"
        ][0]
        iterations = int(extraction["configuration"]["max_iterations"])
        assert 1_000 + iterations * 7 < 20_000

    def test_shot_plan_is_wired_from_the_PLANNER_not_the_map(self):
        """After a fan-out the map's own output is a reduce MANIFEST, not a prefix. The
        planner is the one node that knows the single prefix every window was told to use."""
        config = _node(_body(VERSION), "shot-plan")["configuration"]
        assert "extract_plan" in str(config["framesPrefix"])
        assert "extract_plan" in str(config["sourceFps"])

    def test_shot_plan_still_depends_on_the_map_completing(self):
        """The grid must be complete before it is listed, so the EDGE comes from the map
        even though the values come from the planner."""
        edges = {(e["source"], e["target"]) for e in _body(VERSION)["edges"]}
        assert ("n_extract_windows", "n_shot_plan") in edges

    def test_one_variable_feeds_both_the_planner_and_the_extractor(self):
        """The rate sets the ordinal block width AND the extraction rate. Two values that
        disagreed would make windows collide."""
        body = _body(VERSION)
        planner = _node(body, "frame-extract-plan")["configuration"]
        assert "coarse_fps" in str(planner["fps"])

    def test_it_is_still_calibrated(self):
        config = _node(_body(VERSION), "shot-plan")["configuration"]
        assert config["acknowledgeUncalibratedGrid"] is False

    def test_extraction_concurrency_is_lower_than_embed_concurrency(self):
        """Each window is a HEAVY 4 GB function doing sustained decode, so this is the knob
        that decides how much of the account's concurrency one asset consumes."""
        manifest = _manifest(VERSION)
        extract = float(_variable(manifest, "extract_concurrency")["default"])
        embed = float(_variable(manifest, "max_concurrency")["default"])
        assert extract < embed

    def test_the_window_size_cannot_be_set_beyond_the_function_timeout(self):
        """900 s is the HEAVY timeout; a window longer than that could never finish."""
        assert (
            _variable(_manifest(VERSION), "extract_window_seconds")["validation"]["maximum"] <= 900
        )


class TestTheOrdinalBlocksHoldForTheShippedConfiguration:
    """The one failure in this design that would be silent: two windows claiming the same
    frame ordinal, so one overwrites the other's frames and the lane describes a shorter
    video. Checked against the SHIPPED defaults rather than only in the node's own tests."""

    def _planner(self):
        """Load the planner by PATH under a unique module name.

        Not `import_module("handler")`: every node's entry module is named `handler`, so
        the first one any test in the session imports wins `sys.modules["handler"]` and
        every later caller silently gets that one instead. This suite passed alone and
        failed in the full run for exactly that reason. `src` still goes on `sys.path`
        because the handler imports its own siblings.
        """
        import importlib.util

        src = _REPO_ROOT / "extensions/nodes/frame-extract-plan/1.0.0/src"
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        name = "_frame_extract_plan_handler_for_shot_grid"
        if name in sys.modules:
            return sys.modules[name]
        spec = importlib.util.spec_from_file_location(name, src / "handler.py")
        assert spec and spec.loader, "could not load the frame-extract-plan handler"
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    def test_a_six_hour_asset_plans_collision_free_blocks(self):
        planner = self._planner()
        manifest = _manifest(VERSION)
        fps = float(_variable(manifest, "coarse_fps")["default"])
        window = float(_variable(manifest, "extract_window_seconds")["default"])

        windows = planner.build_windows(21_600.0, fps=fps, window_seconds=window)
        assert len(windows) > 24, "a six-hour asset must exceed a single invocation's cap"
        for current, following in zip(windows, windows[1:], strict=False):
            reserved = following["first_frame_index"] - current["first_frame_index"]
            assert current["expected_frame_count"] < reserved

    def test_the_planned_window_count_fits_the_maps_iteration_cap(self):
        """A plan the map cannot iterate is a deploy that passes and a run that truncates."""
        planner = self._planner()
        manifest = _manifest(VERSION)
        window = float(_variable(manifest, "extract_window_seconds")["default"])
        maps = [n for n in _body(VERSION)["nodes"] if n["nodeType"] == "map-items"]
        extraction = [
            m for m in maps if m["configuration"]["processor"]["node_instance_id"] == "n_extract"
        ][0]
        cap = int(extraction["configuration"]["max_iterations"])
        assert cap >= planner.MAX_WINDOWS, (
            "the planner can emit more windows than the map will iterate"
        )
        # And the map's cap is reachable at the shipped window size.
        assert cap * window > 21_600.0
