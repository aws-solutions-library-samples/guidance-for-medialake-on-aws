"""pyvips/numpy helpers for ``face-detect`` — the node's only native dependency use.

Isolated in its own module for two reasons. The handler stays testable without the
layer (tests inject a stub), and every use of libvips is in one place, which matters
because the reason libvips is here at all is a memory property that is easy to lose:

**pyvips, not Pillow.** libvips decodes a *region* without materialising the whole
image, so cropping a face out of a 4K frame costs the crop rather than the frame. With
Pillow the same operation loads 8.3 million pixels to keep a 200x200 box, and a window
of 30 such frames is what turns a ``HEAVY`` Lambda into an out-of-memory one.

``dhash`` is a **difference** hash rather than an average hash: it compares each pixel
to its right-hand neighbour, so it responds to structure instead of to overall
brightness. That matters directly for the fairness finding — an average hash on a
dark scene collapses toward a constant, and cut detection would then miss shot changes
in exactly the footage where absolute brightness measures already failed.

"""

from __future__ import annotations

import logging
from typing import Any

# Imported at MODULE scope, not lazily inside each function. That is what makes the
# handler's ``_load_imaging`` guard work: a missing 'imaging-python' layer then fails on
# ``import imaging`` with a message naming the layer and calling it a deploy fault,
# instead of surfacing a bare ModuleNotFoundError from three frames down the first time
# a frame is decoded.
import numpy
import pyvips

# 1.0.4: pyvips logs every operation it builds at INFO (about 950 lines per window run on
# a test deployment), which costs run time and log volume and says nothing an operator acts on.
logging.getLogger("pyvips").setLevel(logging.WARNING)

__all__ = ["compose_grid", "crop", "decode", "dhash", "encode_jpeg"]

#: JPEG quality for the grid canvas handed to Rekognition. High enough that packing
#: does not itself cost recall; low enough to stay well inside the 5 MB image limit for
#: a 30-cell grid.
GRID_JPEG_QUALITY = 90

#: Quality for a single-face crop. Higher than the grid: this image becomes a stored
#: biometric vector and a reviewer's evidence, so compression artefacts here are paid
#: for twice.
CROP_JPEG_QUALITY = 95


def decode(data: bytes) -> Any:
    """Decode image bytes into a pyvips image.

    ``access="random"``, NOT ``"sequential"``. Sequential access lets libvips stream a
    single top-to-bottom pass without buffering the raster, which is a real memory win —
    and it is wrong for every way this module actually uses a decoded frame:

    * :func:`compose_grid` inserts many frames into one canvas, and the canvas is
      generated in its own scanline order, so each source is read as its cells are
      reached rather than in one forward sweep.
    * :func:`crop` cuts a box out of the middle of a frame, and a frame yields ONE crop
      PER DETECTED FACE — the second crop reads lines the first has already passed.
    * :func:`dhash` reads the whole frame, after which any later use is a re-read.

    libvips enforces the promise: a sequential image read out of order fails the
    operation with ``VipsJpeg: out of order read at line N``, surfacing from whatever
    happened to trigger evaluation. Live, that was
    ``unable to call jpegsave_buffer / VipsJpeg: out of order read at line 720`` when
    encoding the composed grid — an error naming the ENCODE, not the decode mode that
    caused it, and not any of the reads that went backwards.

    The memory this gives up is bounded and affordable: a 1280x720 RGB frame is ~2.7 MB
    of raster, so a 30-cell window is ~83 MB against this node's 3008 MB (1.0.4).
    """
    return pyvips.Image.new_from_buffer(data, "", access="random")


def encode_jpeg(image: Any, *, quality: int = GRID_JPEG_QUALITY) -> bytes:
    """Encode a pyvips image as JPEG bytes."""
    return image.jpegsave_buffer(Q=quality, strip=True)


def compose_grid(
    images: list[Any], plan: Any, canvas_width: int, canvas_height: int
) -> Any:
    """Place each image into its cell on a black canvas.

    Each frame is scaled to **fit** its cell, preserving aspect ratio, and centred.
    Stretching would distort faces, and a distorted face is a worse detection and a
    worse vector; the black margin costs nothing but pixels Rekognition ignores.

    The placement comes from :func:`medialake_node_core.faces.fit_in_cell`, which is also
    what ``unmap_grid_box`` undoes with. It used to be computed here and assumed away
    there — so every frame whose aspect ratio differed from its cell's had its detections
    mapped back into the wrong sub-rectangle, and the resulting crop missed the face.
    One definition, used by both directions, is the only thing that keeps them agreeing.
    """
    import pyvips
    from medialake_node_core.faces import fit_in_cell

    canvas = pyvips.Image.black(canvas_width, canvas_height, bands=3)
    for image, cell in zip(images, plan.cells, strict=True):
        placement = fit_in_cell(image.width, image.height, cell)
        resized = image.resize(placement.width / image.width)
        if resized.bands == 1:
            resized = resized.bandjoin([resized, resized])
        elif resized.bands > 3:
            resized = resized[:3]
        canvas = canvas.insert(resized, placement.x, placement.y)
    return canvas


def crop(image: Any, box: dict[str, float], *, padding: float = 0.25) -> Any:
    """Cut a padded single-face crop out of a frame.

    Padding is **fixed**, ``SearchFacesByImage`` searches with only the
    largest face in the input, so every search input must be a single-face crop cut
    from the source frame using the track's bounding box with fixed padding — never a
    frame, never a grid. Fixed rather than adaptive so two crops of the same person from
    different frames are framed comparably; a variable margin changes the vector.

    The box is clamped to the image, so a face at the edge yields a smaller crop rather
    than an error.
    """
    left = box.get("Left", 0.0) * image.width
    top = box.get("Top", 0.0) * image.height
    width = box.get("Width", 0.0) * image.width
    height = box.get("Height", 0.0) * image.height

    pad_x = width * padding
    pad_y = height * padding
    left = max(0, int(left - pad_x))
    top = max(0, int(top - pad_y))
    width = min(image.width - left, int(width + 2 * pad_x))
    height = min(image.height - top, int(height + 2 * pad_y))
    if width <= 0 or height <= 0:
        raise ValueError(
            f"crop box {box} does not intersect the {image.width}x{image.height} frame"
        )
    return image.crop(left, top, width, height)


def dhash(image: Any, *, side: int = 8) -> str:
    """Hex difference hash — the cut-detection signal.

    Difference rather than average: each pixel is compared to its right-hand
    neighbour, so the hash responds to structure and not to overall brightness. An
    average hash on a dark scene collapses toward a constant, and cut detection would
    then miss shot changes in precisely the footage where absolute brightness measures
    already failed.
    """
    grey = image.colourspace("b-w").resize(
        (side + 1) / image.width, vscale=side / image.height
    )
    raster = numpy.ndarray(
        buffer=grey.write_to_memory(),
        dtype=numpy.uint8,
        shape=(grey.height, grey.width, grey.bands),
    )[:, :, 0]
    bits = raster[:, 1:] > raster[:, :-1]
    value = 0
    for bit in bits.flatten():
        value = (value << 1) | int(bit)
    # Fixed width so hamming_distance can refuse a length mismatch rather than
    # silently comparing a truncated hash (which would read as "identical frames").
    return f"{value:0{side * side // 4}x}"
