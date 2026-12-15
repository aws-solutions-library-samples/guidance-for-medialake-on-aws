"""Packaging lint / manifest conformance suite for migration cohorts A & B.

Cohort A: five migrated Python media & asset nodes.
Cohort B: three migrated JavaScript (Node 24) media nodes.

Validates that each migrated node's manifest declares:

* a ``face: true|false`` flag on every field,
* a top-level ``deterministic`` boolean (reuse identity),
* complete typed connection handles (name, kinds, label; the rest per the Handle model),
* typed essence outputs — a bare/untyped (``["any"]``-only) output on a node
  that produces media artifacts fails the packaging lint.

Handles author ``kinds`` (+ optional ``shape``) since the handle contract (A, B);
the legacy ``types`` list is DERIVED from them and is not a manifest key. Where a
check here is about the old ``types`` meaning, it reads the derived list through
``_manifest_support.derived_types`` — the platform's own writer — rather than
re-implementing the derivation.

Run with:
    pytest extensions/nodes/tests/test_manifest_conformance.py -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _manifest_support import derived_types, validate_handle

NODES_DIR = Path(__file__).resolve().parent.parent

PYTHON_MEDIA_NODES = [
    "mediaconvert-submit",
    "mediaconvert-proxy-finalize",
    "s3-copy",
    "representation-register",
    "update-asset-metadata",
]

# Cohort B: JavaScript nodes on the async-only Node 24 wrapper.
JS_NODES = [
    "image-metadata-extract",
    "source-media-info",
]

# Shipped nodes deliberately NOT under conformance lint yet, with the reason.
# This registry is a CEILING: it may shrink, never grow.
#
# `image-proxy` is here because of how this suite came to be red. It listed a
# node named `image-proxy-thumbnail`, which has NEVER existed — the name was an
# error in the imaging plan doc, since corrected ("there is no
# `image-proxy-thumbnail` node"). The manifest path therefore never resolved and
# the `manifest` fixture raised for every case it fed: 1 failure + 7 errors.
#
# The real node is `image-proxy`. Because the suite was pointed at a phantom, that
# node has never actually been linted, and it does not meet the contract: no
# top-level `deterministic`, no `required` on its connection handles, and no `face`
# flags on its fields.
#
# Bringing it to contract is a semantic change, not a formatting one —
# `deterministic` governs step reuse and `face` governs UI surfacing — and it
# needs a decision on whether to amend the shipped version or mint a new
# one. That is tracked on the ticket rather than settled here.
#
# The node is already registered in every other table here (essence-producing,
# expected determinism, expected handle types — the last re-derived from the
# shipped 1.0.0 manifest), so promoting it is a one-line cohort change once the
# manifest decision is made.
#
# SCOPE, MEASURED: `image-proxy` is not a special case. Across
# `extensions/nodes/`, 41 of 79 shipped node-manifest.json files (32 distinct
# nodes) do not meet this contract — most commonly missing `required` on their
# handles. That is why the cohort lists above are a CURATED scope of migrated
# nodes rather than a directory walk: this suite lints the nodes that have been
# brought to the modern contract, and the rest are a migration, not a test bug.
# Widening the suite to every version of every node on disk is that migration,
# and it is tracked on the ticket.
NOT_YET_CONFORMANT = {"image-proxy"}

# Extension nodes authored natively against the modern manifest contract
# held to the same packaging lint as the migrated cohorts.
EXTENSION_NODES = [
    "tmdb-lookup",
    # The second dedicated metadata node.
    "update-entity-metadata",
    # Review Service: the Human Review pipeline gate node.
    "human-review",
    # The Deep-Zoom tile pyramid node.
    "image-dzi-tiles",
    # Shared delivery primitive: mints a short-lived fetchable URL for a
    # representation so a credential-less external consumer can read the bytes.
    "presign-url",
    # First model-powered analysis node: speech to a timed segment layer.
    "transcribe-audio",
    # PersonaIdentity: the seven-node face appearance pipeline. Backfilled
    # into this suite after the fact — they were the ONLY PersonaIdentity nodes exempt from
    # the packaging lint, while every later node in the same feature (identity-review,
    # identity-apply, appearance-identify, speaker-identify, shot-*) was held to it.
    "face-plan",
    "face-detect",
    "face-track",
    "face-cluster",
    "face-name",
    "face-suggest",
    "face-resolve",
    # PersonaIdentity: the typed identity review gate and the node that applies
    # the decision it returns.
    "identity-review",
    "identity-apply",
    # The join that puts the resolved personId onto the lane rows.
    "appearance-identify",
    # Voice identity binding — evidence-based, no voiceprint.
    "speaker-identify",
    # Sub-second frame extraction. The managed path floors at 1 fps while every
    # threshold was calibrated at 4 fps, so this is what makes the grid reachable.
    "extract-frames",
    # Windows a long asset so the extraction can fan out — what removes the ~2-hour
    # single-invocation ceiling.
    "frame-extract-plan",
    # Native shot detection on DINOv2: plan the coarse grid, embed a batch
    # through the Models Service, fold the fan-out into the `video.shots` lane.
    "shot-plan",
    "shot-embed",
    "shot-detect",
    # Native scene extraction for episodic content: pack the shot lane into
    # image-bounded windows, then read a whole window with a vision model. Listed
    # here from the first version — this suite is the only thing that reads the
    # cohort lists, so a node absent from them has NO conformance coverage at all
    # and nothing says so (the guards below only check the other direction,
    # "declared ⇒ exists on disk").
    "shot-window-plan",
    "analyze-shot-window",
    "assemble-scenes",
    # The asynchronous half of that path: starts a batch speech-to-text job and
    # hands a job handle to wait-for-async-job instead of holding a Lambda open.
    "transcribe-submit",
    # Text-document proxy chain: publishes txt/markdown/csv/json/caption sources
    # as a verbatim managed text proxy + a rendered WebP thumbnail.
    "text-proxy",
    # Subtitle chain: parses/validates a subtitle file into text.subtitles cues.
    "subtitle-parse",
    # A screenplay into the narrative graph, and its
    # scenes onto a cut's timeline.
    "screenplay-parse",
    "script-align",
]

ALL_NODES = PYTHON_MEDIA_NODES + JS_NODES + EXTENSION_NODES

# Nodes whose outputs carry media essence (bytes / registered artifacts).
# Their output handles must be specifically typed, never just ["any"].
ESSENCE_PRODUCING_NODES = {
    "mediaconvert-submit",
    "mediaconvert-proxy-finalize",
    "s3-copy",
    "representation-register",
    "image-proxy",
    "image-dzi-tiles",
    "text-proxy",
}


def _load_manifest(node_name: str) -> dict:
    path = NODES_DIR / node_name / "1.0.0" / "node-manifest.json"
    assert path.is_file(), f"Missing manifest: {path}"
    return json.loads(path.read_text())


@pytest.fixture(params=ALL_NODES)
def node_name(request):
    return request.param


@pytest.fixture
def manifest(node_name):
    return _load_manifest(node_name)


# ---------------------------------------------------------------------------
# Face flag on every field
# ---------------------------------------------------------------------------


def test_all_fields_have_face_flag(node_name, manifest):
    fields = manifest.get("parameters", [])
    assert fields, f"{node_name}: manifest declares no fields"
    for field in fields:
        assert "face" in field, f"{node_name}: field '{field.get('name')}' missing 'face' flag"
        assert isinstance(field["face"], bool), (
            f"{node_name}: field '{field.get('name')}' 'face' must be a boolean"
        )


def test_at_least_one_face_field(node_name, manifest):
    """Every node card should surface at least one primary parameter."""
    faces = [f["name"] for f in manifest.get("parameters", []) if f.get("face") is True]
    assert faces, f"{node_name}: no field has face=true; the node card would be empty"


# ---------------------------------------------------------------------------
# Reuse identity: deterministic flag
# ---------------------------------------------------------------------------

EXPECTED_DETERMINISM = {
    "mediaconvert-submit": False,
    "mediaconvert-proxy-finalize": False,
    "s3-copy": True,
    "representation-register": False,
    "update-asset-metadata": False,
    # Cohort B — all three read/process external media; metadata extraction
    # is environment-dependent (library versions, byte-range probing).
    "image-metadata-extract": False,
    "image-proxy": False,
    "source-media-info": False,
    # Read-only, but it reads external state that changes: the same query against
    # TMDB can return different metadata tomorrow, so an earlier run's output is
    # not this run's answer. Never reusable.
    "tmdb-lookup": False,
    # The versioned write is a
    # side-effecting mutation whose gate outcome depends on live namespace
    # config + run verification — never reusable.
    "update-entity-metadata": False,
    # Review Service: creates a review + pauses on a human decision —
    # a side-effecting, non-deterministic gate, never reusable.
    "human-review": False,
    # Same environment-dependent Sharp/libvips encoding
    # semantics as image-proxy.
    "image-dzi-tiles": False,
    # Every run mints a NEW credential: the signature embeds a fresh timestamp
    # and expiry, and reusing a cached URL would hand out an already-expiring
    # link. Never reusable.
    "presign-url": False,
    # Model inference is not reproducible (provider-side model updates, decode
    # non-determinism) and the node writes a new segment-layer version.
    "transcribe-audio": False,
    # The face cohort, all declared non-reusable.
    # `face-plan` lists S3 (same reason as shot-plan) and `face-detect` / `face-name` call
    # Rekognition; `face-suggest` / `face-resolve` write durable evidence and identities.
    #
    # `face-track` and `face-cluster` are the interesting pair: both are pure folds over
    # upstream detections, which is exactly the reasoning that makes `shot-detect` and
    # `appearance-identify` reusable above. They are recorded as declared — `false` — and
    # NOT flipped here, because this list is a mirror of the manifests and a test backfill
    # is the wrong place to change runtime reuse semantics. `false` is also the safe
    # direction: it forgoes a cache hit, whereas a wrong `true` serves a stale fold. If
    # they should be reusable, that is a manifest change with its own reasoning.
    "face-plan": False,
    "face-detect": False,
    "face-track": False,
    "face-cluster": False,
    "face-name": False,
    "face-suggest": False,
    "face-resolve": False,
    # Opens a review and pauses on a human decision. Never
    # reusable for the same reason human-review is not: the outcome is a person.
    "identity-review": False,
    # Applies that decision by creating and naming people through governed routes.
    # Side-effecting by definition, and the same decision applied twice must converge
    # via the mint key rather than be skipped as cached.
    "identity-apply": False,
    # A pure artifact transform: same appearances plus same overlays yields the same lane
    # rows, and it writes nothing but its own output. The one genuinely reusable node in
    # the identity chain.
    "appearance-identify": True,
    # Creates and names people through governed routes, and the extraction it consumes is
    # a prompt whose output is not reproducible. Never reusable.
    "speaker-identify": False,
    # Writes S3 objects, and ffmpeg output is not byte-identical across builds. Also a
    # re-run after a longer proxy replaced a shorter one must extract the new content.
    "extract-frames": False,
    # Reads a duration reported by an upstream probe, so the same asset can plan differently
    # if the proxy was replaced. Writes nothing, but reuse would hide that.
    "frame-extract-plan": False,
    # Lists S3, so a re-run after more frames arrive must see them rather than a cached
    # plan for the frames that existed the first time.
    "shot-plan": False,
    # Calls an external service. The embeddings ARE reproducible for a pinned artifact
    # version — that is what the reference-vector comparison asserts — but the call can fail, spill
    # or be served by a re-published model, so caching a batch would make "which artifact
    # produced these vectors" unanswerable.
    "shot-embed": False,
    # A pure fold: the same embeddings yield the same boundaries, and every threshold is a
    # constant. It reads artifacts and writes its own, and nothing else.
    "shot-detect": True,
    # Pure arithmetic over the shot lane plus a prefix and an fps it is GIVEN: no S3
    # listing, no clock, no randomness. The frame prefix is part of the config, so a
    # reuse key that matches is a run whose frames are genuinely the same ones.
    "shot-window-plan": True,
    # Model inference, and a window is re-read when it is re-run.
    "analyze-shot-window": False,
    # A pure fold, like shot-detect: the same window documents over the same shot lane and
    # the same appearances yield the same scenes, every threshold is config, and the
    # grouping/vote/union tie-breaks are all deterministic by construction. It reads
    # artifacts and writes its own, nothing else.
    "assemble-scenes": True,
    # Every run starts a NEW provider job with a fresh, unguessable name, and the
    # transcript is model inference. Reusing a previous run's output would also
    # hand back a job id that no longer corresponds to this execution's wait.
    "transcribe-submit": False,
    # Writes managed essence under freshly minted representation ids on every
    # run (same publish path as image-proxy) — reusing a cached step would
    # register components pointing at another execution's keys.
    "text-proxy": False,
    # Pure function of the source bytes + config: the same file always yields the same
    # cues, report and WebVTT. The staged intermediate is execution-scoped and
    # content-derived, so reusing a prior step's output is exactly right.
    "subtitle-parse": True,
    # Writes the narrative graph through the OMC import. The same script imported twice
    # must CONVERGE through the mint keys, not be skipped as cached — a cached step would
    # report entity ids for a graph that a deletion in between had removed.
    "screenplay-parse": False,
    # Reads the cut's CURRENT transcript and shots lanes, so a re-run after a re-cut or a
    # re-transcription must see them rather than a cached placement of the old ones.
    "script-align": False,
}


def test_has_deterministic_field(node_name, manifest):
    assert "deterministic" in manifest, (
        f"{node_name}: manifest missing top-level 'deterministic' flag"
    )
    assert isinstance(manifest["deterministic"], bool), (
        f"{node_name}: 'deterministic' must be a boolean"
    )


def test_deterministic_value_matches_node_semantics(node_name, manifest):
    assert manifest["deterministic"] is EXPECTED_DETERMINISM[node_name], (
        f"{node_name}: deterministic={manifest['deterministic']} contradicts the "
        f"node's side-effect semantics (expected {EXPECTED_DETERMINISM[node_name]})"
    )


# ---------------------------------------------------------------------------
# Complete typed connection handles
# ---------------------------------------------------------------------------

# Keys an author must WRITE. `kinds`, not `types`: `types` is derived
# (`domain.handles.derived_types`) and no longer authored, so requiring it failed every
# migrated manifest at once. `required` and `description` are not here either — the
# kinds migration writes them only when they differ from the model default, on purpose,
# so their absence is a declared `required: true` / empty description, not a gap.
_HANDLE_REQUIRED_KEYS = ("name", "kinds", "label")


def _assert_handle_complete(node_name: str, direction: str, handle: dict) -> None:
    for key in _HANDLE_REQUIRED_KEYS:
        assert key in handle, (
            f"{node_name}: {direction} handle '{handle.get('name', '?')}' missing '{key}'"
        )
    assert isinstance(handle["name"], str) and handle["name"], (
        f"{node_name}: {direction} handle has empty name"
    )
    # The platform's own model is the rest of the contract: canonical kinds, no `any`
    # beside specific kinds, a boolean `required`, no unknown keys. Checked by the same
    # code the seeder runs, rather than a second hand-written reading of it.
    try:
        validate_handle(handle)
    except Exception as exc:  # pydantic.ValidationError, surfaced with the node named
        raise AssertionError(
            f"{node_name}: {direction} handle '{handle['name']}' is not a valid Handle: {exc}"
        ) from exc


def test_connections_fully_typed(node_name, manifest):
    conns = manifest.get("connections")
    assert conns is not None, f"{node_name}: manifest missing 'connections'"

    inputs = conns.get("inputs", [])
    outputs = conns.get("outputs", [])
    assert outputs, f"{node_name}: manifest declares no output handles"

    for handle in inputs:
        _assert_handle_complete(node_name, "input", handle)
    for handle in outputs:
        _assert_handle_complete(node_name, "output", handle)


def test_handle_names_unique(node_name, manifest):
    conns = manifest.get("connections", {})
    for direction in ("inputs", "outputs"):
        names = [h["name"] for h in conns.get(direction, [])]
        assert len(names) == len(set(names)), (
            f"{node_name}: duplicate {direction} handle names: {names}"
        )


# ---------------------------------------------------------------------------
# Essence outputs must be specifically typed (packaging lint for bare {url})
# ---------------------------------------------------------------------------


def test_essence_outputs_are_specifically_typed(node_name, manifest):
    """A media-producing node whose output is only typed ["any"] is a bare
    {url}-style output and fails the packaging lint."""
    if node_name not in ESSENCE_PRODUCING_NODES:
        pytest.skip("node does not produce media essence")
    for out in manifest["connections"]["outputs"]:
        # The DERIVED list, so a shape counts as specific typing exactly as the
        # invented type strings it replaced did.
        types = set(derived_types(out))
        assert types != {"any"}, (
            f"{node_name}: essence output '{out['name']}' is typed only ['any'] — "
            f"declare specific types (e.g. video, image, artifact, representation, "
            f"s3_uri) so downstream registration is enforceable"
        )


# ---------------------------------------------------------------------------
# Cohort B: exact typed handles for the migrated JS nodes
# ---------------------------------------------------------------------------

# handle name -> expected (kinds, shape), per direction.
#
# Re-derived from the pre-migration `types` table by running it through
# the reviewed one-time migration rule (collapse) —
# NOT copied from the manifests, so this still fails if a manifest drifts from what
# the migration says its handles mean. The old strings are kept beside each entry
# because they are the contract these kinds replace.
JS_EXPECTED_HANDLE_TYPES = {
    "image-metadata-extract": {
        # was: image: [image]
        "inputs": {"image": (["image"], None)},
        # was: metadata: [image_metadata], failure: [error]
        "outputs": {"metadata": (["data"], "image_metadata"), "failure": (["error"], None)},
    },
    # Renamed from `image-proxy-thumbnail`, which is what left this suite red:
    # the manifest path no longer existed, so the fixture raised for every
    # case it fed. Handle names are re-derived from the shipped 1.0.0 manifest —
    # note the input handle is `source`, not `image`.
    "image-proxy": {
        # was: source: [image, s3_uri, any] — `any` absorbs the rest, because
        # listing it beside specific kinds says less, not more.
        "inputs": {"source": (["any"], None)},
        "outputs": {
            "proxy": (["image"], None),
            "thumbnail": (["image"], None),
            "failure": (["error"], None),
        },
    },
    "source-media-info": {
        "inputs": {"source": (["video", "audio"], None)},
        # was: metadata: [media_metadata, video, s3_uri]. main expanded the handle to
        # forward the source essence alongside the probed metadata; `s3_uri` beside an
        # essence kind described the same port and is dropped, and `media_metadata`
        # becomes the shape.
        "outputs": {
            "metadata": (["data", "video"], "media_metadata"),
            "failure": (["error"], None),
        },
    },
}


@pytest.mark.parametrize("js_node", JS_NODES)
def test_js_node_handles_carry_expected_types(js_node):
    """Probe/thumbnail/media-info handles are specifically typed.

    Compares the AUTHORED facts (`kinds`, `shape`), not the derived `types` list:
    asserting on the derivation would test `derived_types`, not this manifest.
    """
    manifest = _load_manifest(js_node)
    expected = JS_EXPECTED_HANDLE_TYPES[js_node]
    for direction in ("inputs", "outputs"):
        actual = {
            h["name"]: (h["kinds"], h.get("shape")) for h in manifest["connections"][direction]
        }
        assert actual == expected[direction], (
            f"{js_node}: {direction} handle kinds {actual} do not match the "
            f"contract {expected[direction]}"
        )


# ---------------------------------------------------------------------------
# The exemption registry cannot rot
#
# A suite that skips a node is only honest if the skip expires by itself. This
# is the same doctrine as KNOWN_FAILING in scripts/ci/backend-domain-tests.sh:
# the list may shrink, never grow, and an entry that starts passing FAILS the
# build so it cannot be quietly forgotten.
# ---------------------------------------------------------------------------


def _unmet_contract_requirements(manifest: dict) -> list[str]:
    """Which conformance requirements a manifest does not currently meet.

    Mirrors the real checks above rather than approximating them, so a PARTIALLY
    migrated manifest cannot read as conformant and get promoted into a cohort it
    would then fail in: `face` is required on EVERY field, not merely one, and
    handles must carry the full `_HANDLE_REQUIRED_KEYS` set, not just `required`.
    """
    unmet: list[str] = []
    if not isinstance(manifest.get("deterministic"), bool):
        unmet.append("top-level 'deterministic' boolean")

    handles = [
        *manifest.get("connections", {}).get("inputs", []),
        *manifest.get("connections", {}).get("outputs", []),
    ]
    if not handles:
        unmet.append("declared connection handles")
    missing_keys = sorted(
        {key for handle in handles for key in _HANDLE_REQUIRED_KEYS if key not in handle}
    )
    if missing_keys:
        unmet.append(f"handle keys {missing_keys} on every connection handle")

    fields = manifest.get("parameters") or []
    if any("face" not in field for field in fields):
        unmet.append("'face' flag on every field")
    return unmet


@pytest.mark.parametrize("unlinted_node", sorted(NOT_YET_CONFORMANT))
def test_an_unlinted_node_still_needs_its_exemption(unlinted_node):
    """When an exempt node starts conforming, this fails and forces its promotion."""
    unmet = _unmet_contract_requirements(_load_manifest(unlinted_node))
    assert unmet, (
        f"{unlinted_node} now meets the manifest contract — remove it from "
        f"NOT_YET_CONFORMANT and add it to the appropriate node cohort so it is "
        f"linted like everything else."
    )


@pytest.mark.parametrize("unlinted_node", sorted(NOT_YET_CONFORMANT))
def test_an_unlinted_node_actually_exists(unlinted_node):
    """The exemption must name a REAL node.

    This is the check whose absence let the suite sit red: it was parametrized
    over `image-proxy-thumbnail`, a node that never existed, and nothing
    asserted that the names in these lists resolve to a manifest on disk.
    """
    path = NODES_DIR / unlinted_node / "1.0.0" / "node-manifest.json"
    assert path.is_file(), (
        f"{unlinted_node} is exempted but has no manifest at {path} — an "
        f"exemption for a node that does not exist is dead weight, not coverage."
    )


@pytest.mark.parametrize("declared_node", sorted(set(ALL_NODES) | NOT_YET_CONFORMANT))
def test_every_declared_node_name_resolves_to_a_manifest(declared_node):
    """No cohort may name a node that is not on disk.

    The root cause of this suite's 1 failure + 7 errors was a name in `JS_NODES`
    with no directory behind it. A missing manifest surfaced as a fixture ERROR
    per test rather than one clear "this node does not exist", which is why it
    read as eight unrelated problems.
    """
    path = NODES_DIR / declared_node / "1.0.0" / "node-manifest.json"
    assert path.is_file(), f"{declared_node} is declared in a cohort but {path} is missing"
