# Segment Image

`segment-image` · latest **1.0.0** · runs as `lambda`

> Finds and masks objects with a Segment Anything model, on an image or on frames sampled from a video, and outputs each instance's score, box and mask.

Finds and masks objects with a Segment Anything model from AI Models, through the Models
Service, and outputs what it found for **Update Asset Metadata**.

- **SAM 2** (for example `facebook/sam2.1-hiera-large`): with no prompt, every object in the
  frame; with **Boxes**, one object per box.
- **SAM 3** (`facebook/sam3`): every instance of each **Concept**, a short phrase such as
  `person` or `microphone`. Each concept is segmented separately and the result says which
  concepts were found.

### What it segments

- After **Extract Frames**, it samples **Frames** frames evenly from the grid and segments each.
- Otherwise it segments the asset's image: an image's viewing proxy or original, or a video's
  thumbnail.

### Output

`segmentation` holds the model, prompt, counts, the concepts found and, per frame, its time,
image URI and instances (score, box in source pixels, mask PNG URI and area). Typical wiring:

```
Manual Trigger → Extract Frames → Segment Image → Update Asset Metadata
                                                  (namespace segmentation.objects or
                                                   segmentation.concepts, sourcePath segmentation)
```

The step waits for its jobs, up to about 14 minutes, so a model whose endpoint is starting
from zero still finishes inside one step. Cost is the model's compute seconds.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | An upstream 'extract-frames' (its 'frames_prefix' is sampled), or anything carrying the asset to segment. With no frames, the asset's image is used: an image asset's viewing proxy or original, or a video's thumbnail. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `segmentation` |  | 'segmentation': the model, prompt, counts and per-frame instances (score, box in source pixels, mask URI). Wire it into Update Asset Metadata with sourcePath 'segmentation' and the segmentation.objects or segmentation.concepts namespace. |
| `failure` |  | Emitted when segmentation fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Segmentation Model | `model_reference` | config |  |  | A Segment Anything model: SAM 2 (objects a box or points mark, or every object in the frame) or SAM 3 (every instance of a text concept). Pick a self-hosted model from AI Models. |
| `concepts` | Concepts | `text` | config | `` |  | SAM 3 only: comma-separated short phrases to find, each segmented separately (for example 'person, microphone, screen'). Leave empty for SAM 2. |
| `boxes` | Boxes | `json` | config |  |  | Optional prompt boxes in source-image pixels: [{"x","y","width","height","label"?}]. SAM 2 segments one object per box; with no boxes and no concepts SAM 2 segments every object. |
| `maxFrames` | Frames | `number` | config | `4` |  | Video: how many frames to sample evenly from the upstream frame grid (1 to 16). |
| `maxInstances` | Instances per frame | `number` | config | `20` |  | The most instances kept per frame and concept, best first (1 to 100). |
| `threshold` | Score threshold | `number` | config |  |  | Keep instances scoring at least this (0 to 1). Empty: the model's default. |
| `assetId` | Asset | `text` | config | `` |  | The asset to segment when no frames come from upstream. Supports {{templates}}; defaults to the triggering asset. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Finds and masks objects with a Segment Anything model, on an image or on |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
