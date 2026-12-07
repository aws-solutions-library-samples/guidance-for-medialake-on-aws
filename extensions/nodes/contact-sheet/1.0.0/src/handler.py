"""``contact-sheet`` — compose a grid of frames into one or more JPEG proof sheets.

A general media primitive: given a list of frames (``[{uri, caption?, timestampSeconds?}]``), or
the ``frames_prefix`` Extract Frames emits (sampled evenly down to one sheet), lay
them out left-to-right, top-to-bottom on a fixed grid, one tile per frame, and burn a small label
into each tile. Frames beyond ``rows × cols`` spill onto further sheets. The sheets are saved as
node artifacts and their ``s3://`` URIs returned, so any consumer — a vision prompt, a review UI,
a QC step — can presign and use them without re-implementing montage composition.

Caption precedence per tile: an explicit ``caption``; else ``"<n>: m:ss"`` from
``timestampSeconds``; else the 1-based tile number. Pass ``label: false`` to burn nothing.

The frames are read with ``ctx.s3`` (the pipeline role); nothing is read from or written to the
asset. ``map_compatible`` and ``read_only`` so a Map can drive one sheet per item.
"""

from __future__ import annotations

import io
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402


class ContactSheetError(RuntimeError):
    """No usable frames to compose."""


#: Extract Frames names its frames ``frame_0001.jpg`` and up (four or more digits).
_FRAME_KEY = re.compile(r"(?:^|/)frame_(\d{4,})\.jpg$")


def _list_prefix_frames(
    ctx: NodeContext, prefix: str, *, fps: Any, start: Any, limit: int
) -> list[dict[str, Any]]:
    """Frames under an ``s3://`` prefix, in order, sampled evenly down to ``limit``.

    Extract Frames emits ``frames_prefix`` (with ``extracted_fps`` and ``start_seconds``),
    not a frame list, so wiring it straight into this node used to fail "no frames"
    (found on a test deployment). The tiles keep their timestamps: frame ``n`` is at
    ``start + (n - 1) / fps``.
    """
    if not prefix.startswith("s3://"):
        raise ContactSheetError(
            f"contact-sheet: framesPrefix must be an s3:// prefix, got {prefix!r}"
        )
    bucket, _, key_prefix = prefix[len("s3://") :].partition("/")
    found: list[tuple[int, str]] = []
    token = None
    while True:
        req: dict[str, Any] = {"Bucket": bucket, "Prefix": key_prefix}
        if token:
            req["ContinuationToken"] = token
        page = ctx.s3.client.list_objects_v2(**req)
        for obj in page.get("Contents") or []:
            m = _FRAME_KEY.search(obj.get("Key", ""))
            if m:
                found.append((int(m.group(1)), obj["Key"]))
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated") or not token:
            break
    found.sort()
    if limit > 0 and len(found) > limit:
        # Even spread across the whole run, first and last frame included.
        step = (len(found) - 1) / (limit - 1) if limit > 1 else 0
        found = [found[round(i * step)] for i in range(limit)]
    try:
        rate = float(fps)
        offset = float(start or 0)
    except (TypeError, ValueError):
        rate, offset = 0.0, 0.0
    frames = []
    for ordinal, key in found:
        frame: dict[str, Any] = {"uri": f"s3://{bucket}/{key}"}
        if rate > 0:
            frame["timestampSeconds"] = offset + (ordinal - 1) / rate
        frames.append(frame)
    return frames


def _frames(ctx: NodeContext, data: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = ctx.config or {}
    src = cfg.get("frames")
    if not isinstance(src, list):
        # A path into the upstream payload, so a producer node's output can feed this directly.
        path = str(cfg.get("framesPath") or "frames")
        node: Any = data
        for part in path.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        src = node
    if not isinstance(src, list) or not src:
        prefix = str(cfg.get("framesPrefix") or data.get("frames_prefix") or "").strip()
        if prefix:
            rows = int(cfg.get("rows") or 4)
            cols = int(cfg.get("cols") or 4)
            limit = int(cfg.get("maxFrames") or rows * cols)
            src = _list_prefix_frames(
                ctx,
                prefix,
                fps=data.get("extracted_fps"),
                start=data.get("start_seconds"),
                limit=limit,
            )
    if not isinstance(src, list) or not src:
        raise ContactSheetError(
            "contact-sheet: no frames — set 'frames', point 'framesPath' at a list of {uri} "
            "items, or connect a node that emits 'frames_prefix' (Extract Frames)"
        )
    frames = [f for f in src if isinstance(f, dict) and f.get("uri")]
    if not frames:
        raise ContactSheetError("contact-sheet: the frame list carries no 'uri' values")
    return frames


def _caption(frame: dict[str, Any], index: int) -> str:
    if frame.get("caption") is not None:
        return str(frame["caption"])
    ts = frame.get("timestampSeconds")
    if ts is not None:
        try:
            whole = int(float(ts))
            return f"{index}: {whole // 60}:{whole % 60:02d}"
        except (TypeError, ValueError):
            pass
    return str(index)


def compose_sheets(
    frames: list[dict[str, Any]],
    fetch: Any,
    *,
    rows: int,
    cols: int,
    tile: tuple[int, int],
    label: bool,
    quality: int,
) -> list[bytes]:
    """Grid the frames into ``rows × cols`` JPEG sheets. Pure given ``fetch``."""
    from PIL import Image, ImageDraw  # noqa: PLC0415

    tw, th = tile
    per_sheet = rows * cols
    sheets: list[bytes] = []
    for start in range(0, len(frames), per_sheet):
        chunk = frames[start : start + per_sheet]
        used_rows = (len(chunk) + cols - 1) // cols
        sheet = Image.new("RGB", (tw * cols, th * max(used_rows, 1)), (0, 0, 0))
        draw = ImageDraw.Draw(sheet)
        for i, f in enumerate(chunk):
            img = Image.open(io.BytesIO(fetch(f["uri"]))).convert("RGB")
            img.thumbnail((tw, th))
            x, y = (i % cols) * tw, (i // cols) * th
            sheet.paste(img, (x + (tw - img.width) // 2, y + (th - img.height) // 2))
            if label:
                text = _caption(f, start + i + 1)
                draw.rectangle([x, y, x + 8 + 7 * len(text), y + 16], fill=(0, 0, 0))
                draw.text((x + 3, y + 2), text, fill=(255, 255, 0))
        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=quality)
        sheets.append(buf.getvalue())
    return sheets


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    cfg = ctx.config or {}
    frames = _frames(ctx, inputs.data or {})
    rows = int(cfg.get("rows") or 4)
    cols = int(cfg.get("cols") or 4)
    tile_w = int(cfg.get("tileWidth") or 320)
    tile_h = int(cfg.get("tileHeight") or 180)
    label = cfg.get("label") is not False
    quality = int(cfg.get("quality") or 88)
    if rows < 1 or cols < 1:
        raise ContactSheetError(f"rows and cols must be >= 1 (got {rows}x{cols})")

    s3 = ctx.s3.client

    def fetch(uri: str) -> bytes:
        bucket, _, key = uri[len("s3://") :].partition("/")
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read()

    images = compose_sheets(
        frames, fetch, rows=rows, cols=cols, tile=(tile_w, tile_h), label=label, quality=quality
    )
    sheets = [
        {"uri": ctx.save_artifact(f"contact-sheet-{i + 1}.jpg", data, "image/jpeg"), "index": i + 1}
        for i, data in enumerate(images)
    ]
    ctx.logger.info(
        "contact-sheet: composed sheets",
        extra={"frames": len(frames), "sheets": len(sheets), "grid": f"{rows}x{cols}"},
    )
    return NodeOutput(
        data={
            "sheets": sheets,
            "sheet_uris": [s["uri"] for s in sheets],
            "sheet_count": len(sheets),
            "frames_used": len(frames),
            "grid": {"rows": rows, "cols": cols, "perSheet": rows * cols},
        }
    )
