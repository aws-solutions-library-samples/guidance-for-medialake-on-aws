# Generate Deep-Zoom Tiles

`image-dzi-tiles` · latest **1.0.0** · runs as `lambda`

> Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master using Sharp/libvips dzsave: 256px WebP tiles at multiple zoom levels, so viewers stream full-resolution detail progressively…

Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master using Sharp/libvips dzsave: 256px WebP tiles at multiple zoom levels, so viewers stream full-resolution detail progressively instead of downloading the master. Gated by a megapixel threshold (default 12MP) — smaller images skip tiling (the viewing proxy suffices). Output keys land under the media plane ({prefix}tiles/image.dzi + image_files/...), served unsigned via the cookie-gated /media/tiles/* CloudFront behavior.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `image` |  | Image master to tile (typically the source_original representation) |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `tiles` |  | DZI descriptor + tile pyramid fileset. Registered as a 'tiles' Representation on the asset (the transform layer derives dziPath from it). Absent when the source is below the megapixel threshold (skipped=true in the output data). |
| `failure` |  | Emitted when tiling fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source image. Leave blank to resolve it from the upstream node's output. |
| `threshold_mp` | Tiling Threshold (megapixels) | `number` | config | `12` |  | Only tile images at or above this many megapixels; smaller images skip tiling (the viewing proxy suffices) |
| `tile_size` | Tile Size | `number (integer)` | config | `256` |  | Tile edge length in pixels |
| `tile_overlap` | Tile Overlap | `number (integer)` | config | `1` |  | Overlap pixels between adjacent tiles (DZI standard is 1) |
| `output_quality` | Tile Quality | `slider (integer)` | config | `80` |  | WebP tile quality (1-100) |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master using |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
