"""The embedding tier names and floors are written down twice; the copies must agree.

``voice-embed-submit`` GRADES each utterance into a tier and ``cluster-speakers`` acts on
that tier — clustering ``high`` and assigning ``low`` to the nearest centroid. They are
separate Lambda zips with separate dependency sets and neither can import the other, so
both carry the literals.

**A disagreement is silent and it collapses the speaker count.** If the producer emits a
name the consumer does not recognise, every vector is treated as the tier the consumer
defaults to. Defaulting to ``low`` means nothing is clustered, there are no centroids,
and the run reports one speaker or none — with no error anywhere, because each node is
internally consistent. That is the same defect shape as the event-source drift that parked
an execution in ``wait_transcribe``, and it is caught the same way: by checking the files
against each other rather than trusting review.

The FLOORS are also asserted against m2cv6's own defaults, because their ORDER is
load-bearing: ``soft_embedding_min_sec`` is the LOWER of the two, and inverting them marks
every high-quality embedding as assignment-only.

"""

from __future__ import annotations

import ast
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent

#: The tier floors and names moved OUT of the handler into ``regions.py`` when
#: ``voice-embed-batches`` was added and needed to grade utterances identically. The gate
#: follows them: they are the same values in the same node, and this file is about whether the
#: PRODUCER and the CONSUMER agree, not about which module the producer keeps them in.
_SUBMIT = _NODES_ROOT / "voice-embed-submit/1.0.0/src/regions.py"
_CLUSTER = _NODES_ROOT / "cluster-speakers/1.0.0/src/clustering.py"

#: m2cv6's ``DEFAULT_MIN_EMBEDDING_DURATION_SEC`` and ``DEFAULT_SOFT_EMBEDDING_MIN_SEC``
#: from ``lib/input_schema.py`` in the deployed image. Asserted as literals rather than
#: imported from either node, so "the two agree" cannot mean "both drifted together".
M2CV6_MIN_EMBEDDING_DURATION_SEC = 0.75
M2CV6_SOFT_EMBEDDING_MIN_SEC = 0.30

#: The tier names m2cv6 writes into ``embeddings_{n}.json`` as ``quality``.
M2CV6_TIER_NAMES = ("high", "low")


def _module_constants(path: Path) -> dict[str, object]:
    """Module-level literal assignments, read WITHOUT importing.

    Read via ``ast`` on purpose: importing either module needs its own layer on
    ``sys.path``, and reading the source is what makes this a check on the two FILES
    rather than on whatever a fixture injected.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, object] = {}
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = list(node.targets)
        else:
            continue
        if not isinstance(node.value, ast.Constant):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                found[target.id] = node.value.value
    return found


def test_both_files_exist_where_this_gate_expects_them():
    """A rename would otherwise make this pass by finding nothing to compare."""
    assert _SUBMIT.is_file(), _SUBMIT
    assert _CLUSTER.is_file(), _CLUSTER


def test_the_tier_names_agree_across_the_two_nodes():
    submit = _module_constants(_SUBMIT)
    cluster = _module_constants(_CLUSTER)

    for name in ("QUALITY_HIGH", "QUALITY_LOW"):
        assert submit[name] == cluster[name], (
            f"{name} is {submit[name]!r} in voice-embed-submit and {cluster[name]!r} in "
            "cluster-speakers. The consumer would fall back to its default tier for every "
            "vector — and defaulting to 'low' clusters nothing, so the run reports one "
            "speaker with no error anywhere."
        )


def test_the_tier_names_are_the_ones_m2cv6_writes():
    submit = _module_constants(_SUBMIT)
    assert (submit["QUALITY_HIGH"], submit["QUALITY_LOW"]) == M2CV6_TIER_NAMES


def test_the_floors_match_m2cv6s_defaults():
    submit = _module_constants(_SUBMIT)

    assert submit["MIN_EMBEDDING_DURATION_SEC"] == M2CV6_MIN_EMBEDDING_DURATION_SEC
    assert submit["SOFT_EMBEDDING_MIN_SEC"] == M2CV6_SOFT_EMBEDDING_MIN_SEC


def test_the_soft_floor_is_the_lower_of_the_two():
    """Inverting them marks every high-quality embedding as assignment-only.

    The node refuses an inverted pair at runtime, but the defaults themselves must never
    be the inverted case — a refusal at runtime is a broken pipeline, not a caught bug.
    """
    submit = _module_constants(_SUBMIT)
    soft = float(submit["SOFT_EMBEDDING_MIN_SEC"])  # type: ignore[arg-type]
    high = float(submit["MIN_EMBEDDING_DURATION_SEC"])  # type: ignore[arg-type]

    assert 0.0 < soft < high, (
        f"soft floor {soft} must sit strictly below the high floor {high}: the soft tier "
        "is the wider, more permissive one"
    )
