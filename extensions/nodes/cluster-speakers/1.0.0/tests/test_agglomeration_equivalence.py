"""1.0.1's agglomeration must reproduce 1.0.0's bit for bit, only faster.

1.0.0 recomputed the average linkage of EVERY cluster pair on every merge. At 1366
voiceprints that is ~1.3e9 pure-Python additions and the node timed out against its 300 s
budget, on every retry (test deployment, 2026-11-05). 1.0.1 caches the linkage of pairs a merge did
not touch and keeps a per-row minimum. Each cached value is the same expression over the
same members in the same order, so nothing may move: not a merge height, not a label, not a
tie decision. This runs the 1.0.0 implementation as the reference over random inputs built to
produce exact ties (duplicated and coarsely quantised vectors), on top of the golden fixture.

"""

from __future__ import annotations

import importlib.util
import random
import sys
import time
from pathlib import Path

import pytest
from clustering import _agglomerate_all, _distance_matrix, _normalise

_REFERENCE = Path(__file__).resolve().parents[2] / "1.0.0" / "src" / "clustering.py"


def _reference():
    name = "_cluster_speakers_1_0_0"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _REFERENCE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before executing: @dataclass resolves its string annotations through
    # sys.modules[cls.__module__].
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _vectors(seed: int, n: int, dims: int, speakers: int, quantise: bool) -> list[list[float]]:
    rng = random.Random(seed)
    centres = [[rng.gauss(0, 1) for _ in range(dims)] for _ in range(speakers)]
    out = []
    for i in range(n):
        if out and rng.random() < 0.15:
            out.append(list(rng.choice(out)))  # an exact duplicate: a zero-distance tie
            continue
        v = [x + rng.gauss(0, 0.7) for x in centres[i % speakers]]
        if quantise:
            v = [round(x) for x in v]  # few distinct values: many equal distances
        out.append(_normalise(v) if any(v) else v)
    return out


@pytest.mark.parametrize("seed", range(40))
def test_matches_1_0_0_exactly(seed: int) -> None:
    rng = random.Random(seed)
    vectors = _vectors(
        seed,
        n=rng.randint(2, 70),
        dims=rng.choice([3, 8, 32]),
        speakers=rng.randint(1, 6),
        quantise=seed % 2 == 0,
    )
    dist = _distance_matrix(vectors)
    expected = _reference()._agglomerate_all(vectors, dist=dist)
    assert _agglomerate_all(vectors, dist=dist) == expected


def test_single_vector() -> None:
    assert _agglomerate_all([[1.0, 0.0]]) == _reference()._agglomerate_all([[1.0, 0.0]])


def test_a_long_asset_agglomerates_well_inside_the_budget() -> None:
    """The size that timed out: 1366 voiceprints. 1.0.0 took ~110 s here on a laptop
    (several times that on a 1 GB arm64 Lambda); the budget for the whole node is 300 s."""
    vectors = _vectors(7, n=1366, dims=256, speakers=6, quantise=False)
    dist = _distance_matrix(vectors)
    started = time.perf_counter()
    labels_by_k, heights = _agglomerate_all(vectors, dist=dist)
    elapsed = time.perf_counter() - started
    assert len(heights) == 1365 and set(labels_by_k) == set(range(1, 1367))
    assert elapsed < 30, f"agglomeration took {elapsed:.1f}s"
