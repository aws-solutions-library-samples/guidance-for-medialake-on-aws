"""screenplay-parse — formats, the OMC requests, and the handler over fakes.

The fixtures under ``tests/fixtures/`` are synthetic ("Example Feature"): no real
script, no real names.
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput
from omc_payload import BATCH_MAX_LINKS, BATCH_MAX_OBJECTS, SCOPE, plan_requests
from screenplay_formats import (
    FDX,
    FOUNTAIN,
    DialogueLine,
    Scene,
    Screenplay,
    UnsupportedScreenplayError,
    detect_format,
    display_name,
    parse_fdx,
    parse_fountain,
    parse_heading,
    split_cue,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FOUNTAIN_SCRIPT = (FIXTURES / "example-feature.fountain").read_bytes()
FDX_SCRIPT = (FIXTURES / "example-feature.fdx").read_bytes()


# ---------------------------------------------------------------------------
# Headings and cues
# ---------------------------------------------------------------------------


class TestHeadings:
    @pytest.mark.parametrize(
        ("text", "int_ext", "location", "sub", "time", "number"),
        [
            ("INT. LANTERN HOUSE - KITCHEN - DAY", "INT", "LANTERN HOUSE", "KITCHEN", "DAY", None),
            ("INT./EXT. CAR - MOVING - NIGHT", "INT-EXT", "CAR", "MOVING", "NIGHT", None),
            ("I/E HALLWAY - CONTINUOUS", "INT-EXT", "HALLWAY", None, "CONTINUOUS", None),
            ("EXT. ROOF - NORTH SIDE", "EXT", "ROOF", "NORTH SIDE", None, None),
            ("INT. HOUSE - DAY (FLASHBACK)", "INT", "HOUSE", None, "DAY", None),
            ("EST. HARBOUR - DAWN #12A#", "EST", "HARBOUR", None, "DAWN", "12A"),
            ("int. diner – night", "INT", "diner", None, "NIGHT", None),
        ],
    )
    def test_a_heading_splits_into_its_parts(self, text, int_ext, location, sub, time, number):
        scene = parse_heading(text, ordinal=1)
        assert (scene.int_ext, scene.location, scene.sub_location, scene.time_of_day) == (
            int_ext,
            location,
            sub,
            time,
        )
        assert scene.number == number
        # The heading as written survives, without the scene-number markup.
        assert "#" not in scene.heading

    def test_a_forced_heading_has_no_int_ext(self):
        scene = parse_heading("SNIPER SCOPE POV", ordinal=3, forced=True)
        assert (scene.int_ext, scene.setting, scene.time_of_day) == (None, "SNIPER SCOPE POV", None)

    @pytest.mark.parametrize(
        ("cue", "expected"),
        [
            ("MOM (O.S.)", ("MOM", "O.S.", False)),
            ("@McCLANE", ("McCLANE", None, False)),
            ("ADA ^", ("ADA", None, True)),
            ("SARAH (V.O.) (CONT'D)", ("SARAH", "V.O., CONT'D", False)),
        ],
    )
    def test_a_cue_names_the_character_not_the_delivery(self, cue, expected):
        assert split_cue(cue) == expected

    def test_display_names_are_title_cased_without_breaking_apostrophes(self):
        assert display_name("LANTERN HOUSE") == "Lantern House"
        assert display_name("DON'T LOOK") == "Don't Look"
        assert display_name("Already Mixed") == "Already Mixed"


# ---------------------------------------------------------------------------
# Fountain
# ---------------------------------------------------------------------------


class TestFountain:
    @pytest.fixture(scope="class")
    def script(self) -> Screenplay:
        return parse_fountain(FOUNTAIN_SCRIPT.decode())

    def test_reads_the_title_page(self, script):
        assert script.title == "Example Feature"
        assert script.title_page["author"] == "Example Writer"

    def test_every_heading_opens_a_scene_in_order(self, script):
        assert [(s.number, s.heading) for s in script.scenes] == [
            ("1", "EXT. LANTERN HOUSE - NIGHT"),
            ("2", "INT. LANTERN HOUSE - KITCHEN - DAY"),
            ("3", "INT. HARBOR DINER - NIGHT"),
            ("4", "EST. COASTLINE - DAWN"),
        ]

    def test_dialogue_keeps_its_speaker_and_drops_the_delivery(self, script):
        arrival, kitchen, diner, _coast = script.scenes
        assert [line.character for line in arrival.dialogue] == ["ADA", "ADA"]
        assert arrival.dialogue[1] == DialogueLine("ADA", "You remembered me.", None, "CONT'D")
        assert kitchen.dialogue[1].parenthetical == "quietly"
        assert kitchen.characters == ["MILO", "ADA"]
        assert diner.characters == ["NIGHT CLERK", "ADA"]
        assert diner.dialogue[1].extension == "V.O."

    def test_both_halves_of_dual_dialogue_are_marked(self, script):
        kitchen = script.scenes[1]
        assert [(line.text, line.dual) for line in kitchen.dialogue[-2:]] == [
            ("Friday.", True),
            ("Saturday.", True),
        ]

    def test_what_is_not_the_story_is_left_out(self, script):
        everything = json.dumps([[s.action, [d.text for d in s.dialogue]] for s in script.scenes])
        for absent in ("ACT ONE", "comes home", "Pickup", "The roof leaks", "CUT TO", "THE END"):
            assert absent not in everything

    def test_action_paragraphs_are_kept(self, script):
        assert script.scenes[0].action[0].startswith("Rain. A taxi pulls up.")
        assert script.scenes[3].action == [
            "The coast road at first light. The Lantern House, small against the cliffs."
        ]

    def test_an_all_caps_line_without_dialogue_is_action(self):
        script = parse_fountain("INT. ROOM - DAY\n\nBANG!\n\nNothing moves.\n")
        assert script.scenes[0].action == ["BANG!", "Nothing moves."]
        assert script.scenes[0].dialogue == []


# ---------------------------------------------------------------------------
# FDX
# ---------------------------------------------------------------------------


class TestFdx:
    def test_reads_scenes_numbers_pages_and_speeches(self):
        script = parse_fdx(FDX_SCRIPT)
        assert script.title == "Example Feature"
        arrival, kitchen = script.scenes
        assert (arrival.number, arrival.page, arrival.time_of_day) == ("1", "1", "NIGHT")
        # Text runs with different styles are one paragraph.
        assert arrival.action == ["Rain. A taxi pulls up. Ada steps out with one suitcase."]
        assert kitchen.dialogue[0].parenthetical == "not looking up"
        assert [(d.character, d.dual) for d in kitchen.dialogue] == [
            ("MILO", False),
            ("MILO", True),
            ("ADA", True),
        ]

    def test_a_dtd_is_refused_before_parsing(self):
        bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><FinalDraft/>'
        with pytest.raises(UnsupportedScreenplayError, match="DTD"):
            parse_fdx(bomb)

    def test_another_xml_document_is_refused(self):
        with pytest.raises(UnsupportedScreenplayError, match="not an FDX document"):
            parse_fdx(b"<?xml version='1.0'?><tt/>")

    def test_the_format_is_sniffed_when_not_declared(self):
        assert detect_format(FDX_SCRIPT, None) == FDX
        assert detect_format(FOUNTAIN_SCRIPT, None) == FOUNTAIN
        assert detect_format(FOUNTAIN_SCRIPT, FDX) == FDX


# ---------------------------------------------------------------------------
# The OMC requests
# ---------------------------------------------------------------------------


def _ids(obj: dict) -> list[str]:
    return [i["identifierValue"] for i in obj["identifier"]]


class TestOmcRequests:
    def test_identities_are_anchored_on_the_production(self):
        script = parse_fountain(FOUNTAIN_SCRIPT.decode())
        plan = plan_requests(script, anchor="entity-feature", production_entity_id="entity-feature")
        [batch] = plan.batches
        classes = [o["entityType"] for o in batch]
        assert classes.count("NarrativeScene") == 4
        assert classes.count("Character") == 3
        assert classes.count("NarrativeLocation") == 3
        work = batch[0]
        assert work["entityType"] == "CreativeWork"
        assert work["identifier"] == [
            {"identifierScope": "medialake", "identifierValue": "entity-feature"}
        ]
        scene = next(o for o in batch if o["entityType"] == "NarrativeScene")
        assert _ids(scene) == ["entity-feature/scn/1"]
        # The heading as written is ONE string; the import reads its parts off it.
        assert scene["slugline"] == "EXT. LANTERN HOUSE - NIGHT"
        assert scene["sceneName"] == {"fullName": "Lantern House"}
        assert {o["identifier"][0]["identifierScope"] for o in batch[1:]} == {SCOPE}

    def test_every_room_of_a_house_is_the_same_story_place(self):
        script = parse_fountain(FOUNTAIN_SCRIPT.decode())
        plan = plan_requests(script, anchor="a", production_entity_id=None)
        places = {
            o["name"]: _ids(o) for o in plan.batches[0] if o["entityType"] == "NarrativeLocation"
        }
        assert places["Lantern House"] == ["a/nloc/lantern-house"]
        assert plan.identities[1].location == plan.identities[2].location

    def test_without_a_production_there_is_no_creative_work(self):
        plan = plan_requests(
            parse_fountain(FOUNTAIN_SCRIPT.decode()), anchor="asset-1", production_entity_id=None
        )
        assert all(o["entityType"] != "CreativeWork" for o in plan.batches[0])

    def test_a_repeated_scene_number_keeps_a_separate_identity(self):
        script = Screenplay(
            FOUNTAIN,
            [Scene(1, "INT. A - DAY", number="5"), Scene(2, "INT. B - DAY", number="5")],
        )
        plan = plan_requests(script, anchor="x", production_entity_id=None)
        assert [plan.identities[n].scene for n in (1, 2)] == ["x/scn/5", "x/scn/5~2"]

    def test_a_long_script_is_split_into_requests_the_route_accepts(self):
        scenes = []
        for n in range(1, 121):
            scene = Scene(n, f"INT. PLACE {n % 9} - DAY", number=str(n), location=f"PLACE {n % 9}")
            scene.dialogue = [
                DialogueLine(f"PERSON {n % 40 + k}", "Hello there.") for k in range(6)
            ]
            scenes.append(scene)
        plan = plan_requests(
            Screenplay(FOUNTAIN, scenes), anchor="feat", production_entity_id="entity-feat"
        )
        assert len(plan.batches) > 1
        written = set()
        for batch in plan.batches:
            assert len(batch) <= BATCH_MAX_OBJECTS
            links = sum(
                len(o["Context"][0]["features"].get("Character", []))
                + len(o["Context"][0]["features"].get("NarrativeLocation", []))
                + 1
                for o in batch
                if o["entityType"] == "NarrativeScene"
            )
            assert links <= BATCH_MAX_LINKS
            # Self-contained: every character a batch's scenes name is in the batch.
            named = {
                ref["identifier"][0]["identifierValue"]
                for o in batch
                if o["entityType"] == "NarrativeScene"
                for ref in o["Context"][0]["features"].get("Character", [])
            }
            carried = {_ids(o)[0] for o in batch if o["entityType"] == "Character"}
            assert named <= carried
            written.update(_ids(o)[0] for o in batch if o["entityType"] == "NarrativeScene")
        assert len(written) == 120


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------


class _FakeS3Client:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.reads: list[tuple[str, str]] = []

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        self.reads.append((Bucket, Key))
        return {"Body": io.BytesIO(self.body)}


class _FakeS3:
    def __init__(self, body: bytes) -> None:
        self.client = _FakeS3Client(body)
        self.saved: dict[str, bytes] = {}

    def put_bytes(self, uri: str, body: bytes, content_type: str) -> None:
        self.saved[uri] = body


class _FakeAssets:
    def __init__(self) -> None:
        self.resolved: list[str] = []

    def resolve_subject(self, asset_id: str, *, accepts: list[str]):
        self.resolved.append(asset_id)
        uri = f"s3://content/{asset_id}/script.fountain"
        return SimpleNamespace(primary=lambda: SimpleNamespace(uri=uri))


class _Response:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict:
        return self._body


class _FakeImport:
    """Answers ``POST /entities/import/omc`` the way the route reports."""

    def __init__(self, *, incomplete_first: bool = False, reason: str | None = None) -> None:
        self.calls: list[dict] = []
        self._incomplete_first = incomplete_first
        self._reason = reason

    def post(self, url: str, *, json: list, params=None):  # noqa: A002 — the client's own kwarg
        self.calls.append({"url": url, "objects": json, "params": params})
        complete = not (self._incomplete_first and len(self.calls) == 1)
        entities = []
        for obj in json:
            identifier = obj["identifier"][0]
            row = {
                "omcClass": obj["entityType"],
                "identifier": {
                    "scope": identifier["identifierScope"],
                    "value": identifier["identifierValue"],
                },
                "entityId": f"entity-{identifier['identifierValue'].replace('/', '-')}",
                "outcome": "created" if complete else "notAttempted",
            }
            if self._reason and obj["entityType"] == "NarrativeScene":
                row.update(outcome="skipped", reason=self._reason)
            entities.append(row)
        report = {
            "complete": complete,
            "entities": entities,
            "links": [{"outcome": "created"}],
            "problems": [],
        }
        return _Response(200, {"data": report})


def _ctx(
    *, config: dict | None = None, body: bytes = FOUNTAIN_SCRIPT, http=None, subjects=("script-1",)
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="screenplay-parse",
        instance_id="n_parse",
        version="1.0.0",
        node_run_id="nr-1",
        config=config or {},
        s3=_FakeS3(body),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.assets = _FakeAssets()
    ctx.http = http or _FakeImport()
    ctx.subject_asset_ids = list(subjects)
    return ctx


@pytest.fixture(autouse=True)
def _platform(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")


def _run(ctx: NodeContext, data: dict | None = None) -> dict:
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {})).data


def _staged(ctx: NodeContext) -> dict:
    [body] = ctx.s3.saved.values()
    return json.loads(body)


class TestHandler:
    def test_writes_the_narrative_graph_and_stages_the_screenplay(self):
        ctx = _ctx(config={"production_entity_id": "entity-feature"})
        out = _run(ctx)
        [call] = ctx.http.calls
        assert call["url"] == "https://api.example.com/v1/entities/import/omc"
        assert call["params"] is None
        assert out["import"]["mode"] == "write"
        assert out["summary"]["scene_count"] == 4
        assert out["summary"]["character_count"] == 3
        assert out["scenes"][0]["entity_id"] == "entity-entity-feature-scn-1"
        staged = _staged(ctx)
        assert out["screenplay"]["uri"].endswith("/nodes/n_parse/artifacts/screenplay.json")
        assert staged["scenes"][1]["dialogue"][0] == {
            "character": "MILO",
            "text": "They want an answer by Friday.",
        }
        assert staged["scenes"][1]["entity_id"] == "entity-entity-feature-scn-2"

    def test_a_dry_run_asks_the_import_what_it_would_write(self):
        ctx = _ctx(config={"import_mode": "dry_run"})
        out = _run(ctx)
        assert ctx.http.calls[0]["params"] == {"dryRun": "true"}
        assert out["import"]["mode"] == "dry_run"

    def test_parse_only_writes_nothing(self):
        ctx = _ctx(config={"import_mode": "off"})
        out = _run(ctx)
        assert ctx.http.calls == []
        assert out["scenes"][0]["entity_id"] is None
        assert out["import"]["mode"] == "off"

    def test_an_incomplete_request_is_posted_again(self):
        ctx = _ctx(http=_FakeImport(incomplete_first=True))
        out = _run(ctx)
        assert len(ctx.http.calls) == 2
        assert out["import"]["entities"] == {"created": 10}

    def test_a_tenant_without_the_package_fails_with_the_remedy(self):
        ctx = _ctx(http=_FakeImport(reason="this tenant does not publish the narrative-scene type"))
        with pytest.raises(h.PackageNotInstalledError, match="OMC Narrative Package"):
            _run(ctx)

    def test_the_script_is_the_configured_asset_not_the_runs_subject(self):
        """In the alignment pipeline the subject is the CUT."""
        ctx = _ctx(config={"asset_id": "script-9"}, subjects=("cut-1",))
        ctx.subject = SimpleNamespace(
            asset_id="cut-1", primary=lambda: SimpleNamespace(uri="s3://content/cut-1/cut.mov")
        )
        out = _run(ctx, {"asset_id": "cut-1"})
        assert ctx.assets.resolved == ["script-9"]
        assert out["asset_id"] == "script-9"
        assert ctx.s3.client.reads == [("content", "script-9/script.fountain")]

    def test_a_run_on_the_script_reads_the_pre_resolved_subject(self):
        ctx = _ctx(subjects=("script-1",))
        ctx.subject = SimpleNamespace(
            asset_id="script-1",
            primary=lambda: SimpleNamespace(uri="s3://content/script-1/s.fountain"),
        )
        _run(ctx)
        assert ctx.assets.resolved == []

    def test_an_unresolved_template_is_not_an_asset_id(self):
        ctx = _ctx(config={"asset_id": "{{nodes.trigger.output.params.scriptAssetId}}"})
        assert _run(ctx)["asset_id"] == "script-1"

    def test_a_document_with_no_headings_is_refused(self):
        with pytest.raises(ValueError, match="No scene headings"):
            _run(_ctx(body=b"Just some notes about a story.\n"))

    def test_an_fdx_script_is_read_from_its_extension(self):
        ctx = _ctx(config={"source_uri": "s3://content/script-1/draft.fdx"}, body=FDX_SCRIPT)
        assert _run(ctx)["format"] == "fdx"


# ---------------------------------------------------------------------------
# The declared outputs are the real ones
# ---------------------------------------------------------------------------

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_a_write(self):
        out = _run(_ctx(config={"production_entity_id": "entity-feature"}))
        assert_output_matches_manifest(out, _MANIFEST, label="write")

    def test_parse_only(self):
        assert_output_matches_manifest(
            _run(_ctx(config={"import_mode": "off"})), _MANIFEST, label="off"
        )
