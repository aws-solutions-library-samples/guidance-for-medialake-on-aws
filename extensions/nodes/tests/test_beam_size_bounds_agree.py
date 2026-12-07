"""The beam-width bounds are written down three times; the copies must agree.

``transcribe-speech-submit`` validates ``beamSize`` so a pipeline author is refused at the
node, the ONNX ASR image validates it again because it is the thing that pays the cost, and
the Models Service's Zod schema validates it a third time at the REST boundary. Three
copies because none of them can import the others: a Lambda zip, a container image, and a
TypeScript service.

**Why the bound matters more than most.** The decoder runs one forward pass per beam per
token. Exceeding it does not produce a wrong answer — it produces ``Task timed out`` after
burning the whole Lambda wall, which names nothing and costs a full run to discover. If the
node's ceiling drifts ABOVE the image's, the node accepts a width the image refuses after a
cold start plus a 355 MB model download. If it drifts BELOW, a legitimate m2cv6-parity
request is refused for no reason.

The DEFAULT is deliberately NOT asserted equal to m2cv6's 2. m2cv6 fans out over 6-minute
chunks at ``MaxConcurrency: 40``; this image decodes whole assets, and the 608-second corpus
asset already uses ~684 s of a 900 s wall at width 1. That deviation is recorded in
``feature-parity-gaps.md`` rather than hidden, and this file pins that it is a deviation in
the DEFAULT only — the capability and its range match.

"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from _manifest_support import config_schema, parameter_names

_NODES_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _NODES_ROOT.parent.parent

_SUBMIT = _NODES_ROOT / "transcribe-speech-submit/1.0.0/src/handler.py"
_IMAGE = _REPO_ROOT / "extensions/images/onnx-asr/1.0.0/src/handler.py"
_SCHEMA = _REPO_ROOT / "backend/src/models/api/models.ts"

#: m2cv6's ``input_schema.py``: ``beam_size`` must be between 1 and 5, default 2.
M2CV6_MIN_BEAM = 1
M2CV6_MAX_BEAM = 5
M2CV6_DEFAULT_BEAM = 2


def _literal(path: Path, name: str) -> float:
    """A module-level literal, read WITHOUT importing.

    Neither module is importable from this suite — one needs the node middleware layer on
    ``sys.path``, the other needs numpy and onnxruntime. Reading the source also makes this
    a check on the FILES rather than on whatever a fixture injected.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = list(node.targets)
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                assert isinstance(node.value, ast.Constant), (
                    f"{name} in {path.name} is not a literal; this gate compares written-"
                    "down numbers and cannot evaluate an expression"
                )
                return float(node.value.value)
    raise AssertionError(f"{name} not found in {path}")


def test_the_three_files_exist_where_this_gate_expects_them():
    for path in (_SUBMIT, _IMAGE, _SCHEMA):
        assert path.is_file(), path


def test_the_node_and_the_image_share_one_ceiling():
    node = _literal(_SUBMIT, "MAX_BEAM_SIZE")
    image = _literal(_IMAGE, "MAX_BEAM_SIZE")

    assert node == image, (
        f"the node accepts up to {node:.0f} and the image up to {image:.0f}. Above the "
        "image's value the node accepts a width that is refused only after a cold start and "
        "a 355 MB model download; below it, a legitimate parity request is refused for "
        "nothing."
    )


def test_the_ceiling_is_the_one_m2cv6_validates():
    assert _literal(_IMAGE, "MAX_BEAM_SIZE") == M2CV6_MAX_BEAM


def test_both_files_agree_on_what_m2cv6_runs():
    assert _literal(_SUBMIT, "M2CV6_BEAM_SIZE") == M2CV6_DEFAULT_BEAM
    assert _literal(_IMAGE, "M2CV6_BEAM_SIZE") == M2CV6_DEFAULT_BEAM


def test_the_rest_schema_bounds_match_the_same_range():
    """Zod is the third copy, and the first thing a caller hits."""
    source = _SCHEMA.read_text(encoding="utf-8")
    match = re.search(r"beamSize:\s*z\.number\(\)\.int\(\)\.min\((\d+)\)\.max\((\d+)\)", source)
    assert match, (
        "beamSize is not declared on the invoke schema with explicit min/max. Undeclared, "
        "Zod strips it and the width never reaches the model at all."
    )
    assert (int(match.group(1)), int(match.group(2))) == (M2CV6_MIN_BEAM, M2CV6_MAX_BEAM)


def test_the_image_default_is_greedy_and_that_is_a_recorded_deviation():
    """NOT m2cv6's 2, for a measured reason. Pinned so it cannot be changed silently.

    Raising it requires the per-chunk fan-out (a known gap): m2cv6 decodes ~6 minutes per
    invocation, this image decodes the whole asset, and the 608 s corpus asset already uses
    ~684 s of a 900 s wall at width 1.
    """
    assert _literal(_IMAGE, "DEFAULT_BEAM_SIZE") == 1

    documented = _IMAGE.read_text(encoding="utf-8")
    assert "beam_size = 2" in documented, (
        "the deviation from Media2Cloud v6's default must stay documented in the image "
        "handler's docstring; a deviation nobody wrote down is indistinguishable from an "
        "oversight"
    )


def test_the_node_manifest_exposes_the_knob():
    manifest = json.loads(
        (_NODES_ROOT / "transcribe-speech-submit/1.0.0/node-manifest.json").read_text(
            encoding="utf-8"
        )
    )
    # `parameters` is what an author declares, and `config_schema` is derived from it
    # (R4) — so both are read, the schema through the seeder's own generator. `fields`
    # and a stored `config_schema` no longer exist; reading them with `.get` defaults
    # made this assertion fail with an empty set, which read as "the knob vanished".
    declared = parameter_names(manifest) | set(config_schema(manifest).get("properties", {}))
    assert "beamSize" in declared, "a capability with no way to turn it on is not a capability"
