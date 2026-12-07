"""Consistency gate: every module in an image's ``src/`` reaches the image.

These Dockerfiles copy sources FILE BY FILE rather than by directory — deliberately, so
that what ships is an explicit list rather than whatever happens to be in the tree. The
cost of that choice is that adding a module is two edits, and forgetting the second one
is invisible until the container starts.

WHAT IT LOOKS LIKE WHEN IT GOES WRONG

`Runtime.ImportModuleError: Unable to import module 'handler': attempted relative import
with no known parent package`.

Nothing in that message names the missing file, and the misleading part is the *relative
import* clause: the handlers guard their imports with

    try:
        import align
    except ImportError:
        from . import align

so a module absent from the image fails the first branch, and the fallback — which exists
only so the tests can import the same code as a package — fails second and is what gets
reported. So the symptom points at the import style rather than at the omission.

Found exactly this way: `align.py` was added, tested, deployed, and every alignment
request failed at cold start until the missing `COPY` was spotted.

"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_IMAGES = _REPO_ROOT / "extensions" / "images"

#: Modules that deliberately do not ship, with the reason.
#:
#: An entry here is a claim that nothing in the RUNTIME imports the module. Anything
#: imported by a handler, directly or transitively, belongs in a COPY line instead.
_NOT_SHIPPED: frozenset[tuple[str, str]] = frozenset(
    {
        # Word error rate, imported only by `tests/test_wer.py`. It exists to record a
        # measurement baseline for a design gate, not to serve a request, so shipping it
        # would put evaluation code in an inference image for nothing.
        ("onnx-asr", "wer.py"),
    }
)


def _image_versions() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if not _IMAGES.is_dir():
        return found
    for dockerfile in sorted(_IMAGES.glob("*/*/Dockerfile")):
        version_root = dockerfile.parent
        if (version_root / "src").is_dir():
            found.append((f"{version_root.parts[-2]}/{version_root.parts[-1]}", version_root))
    return found


_TARGETS = _image_versions()


def test_images_were_discovered():
    """A move of the image tree must not silently disable this gate."""
    assert _TARGETS, f"no image Dockerfiles with a src/ directory found under {_IMAGES}"


@pytest.mark.parametrize("name,root", _TARGETS, ids=[t[0] for t in _TARGETS])
def test_every_src_module_is_copied_into_the_image(name: str, root: Path):
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    # Match the copied basename regardless of how the COPY is spelled, so a rename of
    # the destination path style does not silently stop this from matching.
    copied = set(re.findall(r"/src/([A-Za-z0-9_]+\.py)", dockerfile))

    missing = sorted(
        path.name
        for path in root.glob("src/*.py")
        if path.name != "__init__.py"
        and path.name not in copied
        and (name.split("/")[0], path.name) not in _NOT_SHIPPED
    )

    assert not missing, (
        f"{name}: these modules exist in src/ but no COPY places them in the image: "
        f"{missing}. The container will fail at cold start with "
        "'Unable to import module' naming the HANDLER rather than the missing file. "
        "Add a COPY line, or record the module in _NOT_SHIPPED with a reason."
    )
