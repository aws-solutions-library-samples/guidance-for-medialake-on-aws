"""``regions.py`` exists twice — the one-request path and the batched path must grade alike.

``voice-embed-submit`` sends ONE request and refuses above the image's 256-region cap;
``voice-embed-batches`` splits past that cap into several. Both grade utterances into m2cv6's
high/low tiers first, and the grade is not cosmetic: only the HIGH tier votes on how many
speakers there are, and the LOW tier is embedded, excluded from clustering, then assigned to the
nearest centroid. A node that graded differently would change the speaker count without changing
anything about the audio.

Neither can import the other — a node is packaged as its own Lambda zip from its own ``src/`` —
so the file is duplicated, and this compares the two BYTE FOR BYTE. Constants alone would not be
enough: the arithmetic that decides how much audio survives overlap removal is the half that
actually assigns the tier.

The transient-failure markers and the per-request cap are checked here too, for the same reason
and against the same pair.

"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from _manifest_support import defaults

_NODES_ROOT = Path(__file__).resolve().parent.parent

_SUBMIT = _NODES_ROOT / "voice-embed-submit/1.0.0"
_BATCHES = _NODES_ROOT / "voice-embed-batches/1.0.0"

_SHARED = ("src/regions.py", "src/spans.py")


def test_both_nodes_exist() -> None:
    """Guard the paths — a rename would make every assertion below vacuous."""
    assert (_SUBMIT / "src/handler.py").is_file()
    assert (_BATCHES / "src/handler.py").is_file()


def test_the_shared_modules_are_identical() -> None:
    for relative in _SHARED:
        submit = (_SUBMIT / relative).read_text(encoding="utf-8")
        batches = (_BATCHES / relative).read_text(encoding="utf-8")
        assert submit == batches, (
            f"{relative} differs between voice-embed-submit and voice-embed-batches. The two "
            "would then grade the same utterances differently, which changes the speaker count "
            "without changing the audio. Copy the file rather than editing one side."
        )


def _constants(path: Path) -> dict[str, float | str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, float | str] = {}
    for node in ast.walk(tree):
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
        if target and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, (int, float, str)) and not isinstance(
                node.value.value, bool
            ):
                found[target] = node.value.value
    return found


def test_the_tier_floors_are_m2cv6s_values() -> None:
    """A narrower assertion so a failure says WHICH number moved.

    The byte comparison above catches everything, but its message cannot tell you that the soft
    floor went from 0.30 to 0.75 — and that is the change most likely to be made on purpose, by
    someone who has not read that it is what stops short replies going unattributed.
    """
    values = _constants(_SUBMIT / "src/regions.py")
    assert values.get("MIN_EMBEDDING_DURATION_SEC") == 0.75
    assert values.get("SOFT_EMBEDDING_MIN_SEC") == 0.30, (
        "the soft tier is why 'yeah' / 'right' get a speaker instead of an empty one; setting "
        "it equal to the high floor disables the tier and reintroduces unattributed sentences"
    )
    assert values.get("QUALITY_HIGH") == "high"
    assert values.get("QUALITY_LOW") == "low"


def _api_region_cap() -> int:
    """The `.max(...)` the Models Service's own Zod schema puts on ``input.regions``.

    Parsed from the schema rather than restated, because the schema is the thing that actually
    rejects the request. It is the SOURCE for both node constants below.
    """
    schema = (_NODES_ROOT.parent.parent / "backend/src/models/api/models.ts").read_text(
        encoding="utf-8"
    )
    start = schema.index("regions: z")
    window = schema[start : start + 4000]
    match = re.search(r"\.max\((\d+)\)\s*\n\s*\.optional\(\)", window)
    assert match is not None, "could not find the regions array .max(...) in models.ts"
    return int(match.group(1))


def test_the_per_request_cap_is_the_apis_not_the_images() -> None:
    """200, not the serving image's 256 — the REST boundary rejects first and lower.

    A 201-256 region request dies at the API with "Invalid request body", which names neither
    the field nor the limit, and never reaches the image. Both nodes said 256 until a
    61-minute asset sent a batch of exactly that; any asset with 201-256 embeddable utterances
    would have failed the same way, past the nodes' own checks.

    Read from the schema so raising the Zod cap and forgetting the nodes — or the reverse —
    fails here rather than in a run.
    """
    api_cap = _api_region_cap()
    submit_cap = _constants(_SUBMIT / "src/handler.py").get("MAX_REGIONS")
    batches_cap = _constants(_BATCHES / "src/handler.py").get("MAX_REGIONS_PER_REQUEST")

    assert submit_cap == api_cap, (
        f"voice-embed-submit refuses above {submit_cap} but the API accepts at most {api_cap}; "
        "the gap is the range that fails with an opaque 'Invalid request body'"
    )
    assert batches_cap == api_cap, (
        f"voice-embed-batches batches to {batches_cap} but the API accepts at most {api_cap}"
    )


def test_the_batched_default_matches_the_constant() -> None:
    """The manifest's default is what a pipeline author actually gets."""
    manifest = json.loads((_BATCHES / "node-manifest.json").read_text(encoding="utf-8"))
    # A parameter's own `default` (R4) — `default_values` is no longer a manifest key.
    assert defaults(manifest)["maxRegionsPerRequest"] == _api_region_cap()


def test_the_transient_markers_agree_with_the_transcription_fan_out() -> None:
    """All three fan-outs retry the same infrastructure faults, for the same signature skew.

    Duplicated because they are separate Lambda zips. If one side dropped a marker, that
    stage alone would start failing a 61-minute run on a fault the others survive.

    The transcription and VAD workers share ``polling.py`` (byte-identical, gated by
    ``test_job_polling_agrees.py``), so reading one of them covers both; the embedding worker
    keeps its own copy in ``batching.py``.
    """
    embed = _constants_tuple(_BATCHES / "src/batching.py", "TRANSIENT_FAILURE_MARKERS")
    polling = _constants_tuple(
        _NODES_ROOT / "transcribe-window/1.0.0/src/polling.py", "TRANSIENT_FAILURE_MARKERS"
    )
    assert embed == polling, (
        "the fan-outs classify transient failures differently:\n"
        f"  embed only:   {sorted(set(embed) - set(polling))}\n"
        f"  polling only: {sorted(set(polling) - set(embed))}"
    )
    assert "signature not yet current" in embed, (
        "the live fault this deployment actually exhibits is missing from the set"
    )


def _constants_tuple(path: Path, name: str) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
        if target == name and isinstance(node.value, ast.Tuple):
            return tuple(
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            )
    raise AssertionError(f"{name} not found as a tuple literal in {path}")
