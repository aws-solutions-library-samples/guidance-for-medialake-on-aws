"""A decoded frame must be randomly accessible, in every node that crops one.

`face-detect`, `face-cluster` and `face-suggest` each carry a copy of the same
`imaging.py`, and all three decoded with ``access="sequential"``. That promises libvips a
single top-to-bottom pass, and all three break the promise:

* ``compose_grid`` inserts many frames into one canvas, which is generated in the canvas's
  own scanline order rather than in one sweep per source.
* ``crop`` cuts a box from the middle of a frame, and a frame yields ONE CROP PER FACE, so
  the second crop reads lines the first already passed.
* ``dhash`` reads the whole frame, making any later use a re-read.

libvips enforces it. Live, `face-appearances-video-pipeline` died in `face_detect` with
``unable to call jpegsave_buffer / VipsJpeg: out of order read at line 720`` — an error
naming the ENCODE that triggered evaluation, not the decode mode that caused it.

Asserted against the CALL rather than against real libvips output, deliberately: libvips is
a system library that is not present in this test environment, and the three node test
suites all substitute a `FakeImage` for pyvips — which is exactly why the real access mode
was never exercised and the bug shipped. Checking the argument is the part that can be
checked everywhere, and it is the part that was wrong.

``image-metadata`` deliberately keeps ``sequential`` and is NOT covered here: it reads a
header without a full decode, which is the one use the promise fits.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

NODES_ROOT = Path(__file__).resolve().parents[1]

#: Every node that decodes a frame and then crops or composes it. ``assign-asset-faces``
#: and ``face-window-detect`` (person-faces) carry the fixed copy from the start.
CROPPING_NODES = [
    "assign-asset-faces",
    "face-cluster",
    "face-detect",
    "face-suggest",
    "face-window-detect",
]


def _load_imaging(node: str, fake_pyvips):
    """Import a node's `imaging` module with its native dependencies replaced.

    Both stubs exist so this runs in the same interpreter the other node suites use.
    `pyvips` is the thing under test. `numpy` is stubbed only because `imaging` imports it
    at module scope for `dhash`; nothing here touches it, and requiring a real numpy would
    make a test about one keyword argument depend on a native wheel.
    """
    path = NODES_ROOT / node / "1.0.0" / "src" / "imaging.py"
    assert path.exists(), f"no imaging.py for {node}"
    sys.modules["pyvips"] = fake_pyvips
    sys.modules.setdefault("numpy", SimpleNamespace(ndarray=object, uint8=int))
    spec = importlib.util.spec_from_file_location(f"imaging_{node.replace('-', '_')}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _RecordingPyvips(SimpleNamespace):
    """Captures the kwargs `new_from_buffer` was called with."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

        outer = self

        class Image:
            @staticmethod
            def new_from_buffer(data, options, **kwargs):
                outer.calls.append(dict(kwargs))
                return SimpleNamespace(width=1280, height=720, bands=3)

            @staticmethod
            def black(width, height, bands=3):
                return SimpleNamespace(width=width, height=height, bands=bands)

        super().__init__(Image=Image)


@pytest.mark.parametrize("node", CROPPING_NODES)
def test_decode_does_not_promise_sequential_access(node: str) -> None:
    """The promise libvips enforces, and that all three broke."""
    fake = _RecordingPyvips()
    imaging = _load_imaging(node, fake)
    imaging.decode(b"\xff\xd8\xff\xd9")
    assert fake.calls, "decode did not call new_from_buffer"
    access = fake.calls[-1].get("access")
    assert access != "sequential", (
        f"{node} decodes with access='sequential', but it crops and/or composes the same "
        "frame more than once. libvips fails such a read with "
        "'VipsJpeg: out of order read at line N', surfacing from whatever triggered "
        "evaluation rather than from the decode."
    )


@pytest.mark.parametrize("node", CROPPING_NODES)
def test_decode_asks_for_random_access_explicitly(node: str) -> None:
    """Explicit rather than defaulted: the mode is the correctness argument here, so it
    should be visible at the call and not a property of whatever libvips defaults to."""
    fake = _RecordingPyvips()
    imaging = _load_imaging(node, fake)
    imaging.decode(b"\xff\xd8\xff\xd9")
    assert fake.calls[-1].get("access") == "random"


@pytest.mark.parametrize("node", CROPPING_NODES)
def test_the_node_really_does_crop_or_compose(node: str) -> None:
    """Guards the premise. If a node stopped cropping and composing, sequential access
    would become legitimate for it and this whole file would be arguing about nothing."""
    fake = _RecordingPyvips()
    imaging = _load_imaging(node, fake)
    assert hasattr(imaging, "crop")
    assert hasattr(imaging, "compose_grid")


def test_every_copy_of_the_imaging_module_is_covered() -> None:
    """These three files are copies of one another, so a fix applied to one is not applied
    to the others. This fails if a fourth copy appears uncovered."""
    copies = sorted(
        p.parts[-4]
        for p in NODES_ROOT.glob("*/1.0.0/src/imaging.py")
        if "compose_grid" in p.read_text(encoding="utf-8")
    )
    assert copies == sorted(CROPPING_NODES), (
        f"the set of nodes carrying a cropping imaging.py changed: {copies}. Add it to "
        "CROPPING_NODES (and fix its access mode) or explain why it may stay sequential."
    )
