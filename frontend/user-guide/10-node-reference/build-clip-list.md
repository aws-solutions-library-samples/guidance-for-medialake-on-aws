# Build Clip List

`build-clip-list` · latest **1.0.0** · runs as `lambda`

> Turns assets and asset segments (a collection's items, a lane's rows, or a list) into an ordered clip list: each clip's name, source range, reel, file and start timecode, laid end to end.

Turns assets and asset segments into an ordered list of clips: what an editor calls each
one, which part of its source it is, and where it lands when the clips are laid end to
end. **Write Edit Decision List** writes the result as an EDL.

```text
List Collection Items  ->  Build Clip List  ->  Write Edit Decision List  ->  Presign URL
```

### What it reads

Items, the way the collection steps read them:

- a collection's items (wire **List Collection Items**; `items` is read by default);
- a lane's rows with a start and end in seconds (shots, scenes, transcript sentences), as
  parts of the run's subject asset or of the `assetId` each row names;
- asset ids, references, or a JSON list in **Items**.

A whole asset becomes one clip from its first frame to its duration. A timed segment
becomes a clip of that range, cut to the asset's own end.

### Where a clip's facts come from

Each asset is read once.

| Fact | From |
|---|---|
| Name | The asset's `clip-name` identifier, else its file name without the extension, else its title, else its id |
| Source file | Its `filename` identifier |
| Reel | Its `reel` identifier, when it carries exactly one |
| Duration | The probed duration, else the original representation's |
| Source timecode | The **Timecode Start** of its video (`technical.video`), else a start timecode in another metadata block, else **Default Source Timecode**, else none |
| Frame rate | The **Frame Rate** of its video (`technical.video`), else the rate probed from its original file, else none |

Reels, tapes and other names are added to an asset with `PUT /assets/{id}/identifiers`.

### Source timecode

An EDL places a source by its own timecode. Media Lake does not read a file's embedded
timecode at ingest, so an asset only has one when something wrote it into its metadata:
`timecodeStart` in the `technical.video` block (a frame index at a rate, written out at
that rate, with drop frame at 29.97 and 59.94), or a timecode written as `HH:MM:SS:FF`
under `timecodeStart` or `startTimecode` in any other block. For every other asset the
clip has no source timecode, and the EDL is written from `00:00:00:00`. That conforms a source whose timecode starts at zero and misplaces one
that does not. `summary.without_source_timecode` counts those clips, and each clip says
where its timecode came from (`source_timecode_from`: `asset`, `default` or `none`).

### Nothing is guessed

These cannot be clips, and are listed under `skipped` with the reason:

- an entity (it has no media);
- a region, a page range or a single instant (not a time range);
- a whole asset whose duration is not known (it has no end);
- a segment that starts past its asset's end.

Set **On Unusable Item** to *Fail the step* to stop instead. A step with no usable item at
all always fails.

### Order and handles

**Order** keeps the items' own order (a collection's order is the cut order), or sorts by
asset then time, or by clip name. **Handles** keeps extra media on each side of a
segment, cut to the asset's start and end.

### Who the step acts as

This step reads assets, not collections, so it acts as the pipeline. The collection step
before it decides which collection the run may read.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. List Collection Items' items are read by default; Items Source Path names another list. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `clips` |  | clips, asset_ids, count, total_duration_ms, skipped and summary. Wire it to Write Edit Decision List. |
| `failure` |  | Structured NodeError when no item can be a clip, an item is refused with On Unusable Item set to fail, or the Asset Service cannot be read. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  |  | What to make clips of, as a JSON list. Each entry is an asset id, a reference ({kind: asset \| asset_segment, ...}), a collection item, or an object with assetId and an extent or start/end in seconds. Empty reads Items Source Path. |
| `itemsSourcePath` | Items Source Path | `text` | config | `items` |  | Dot-path into the upstream output to a list of items, read when Items is empty. A row with a start and end in seconds and no asset id is a part of the run's subject asset. |
| `order` | Order | `select` | config | `as_given` |  | The order of the clips in the cut. |
| `handlesSeconds` | Handles (seconds) | `number` | config | `0` |  | Extra media kept on each side of a segment, cut to the asset's own start and end. A whole asset has none. |
| `defaultSourceTimecode` | Default Source Timecode | `text` | config | `` |  | The start timecode (HH:MM:SS:FF) of an asset whose metadata carries none. Empty leaves it unset, which Write Edit Decision List writes from 00:00:00:00. |
| `onUnusable` | On Unusable Item | `select` | config | `skip` |  | What to do with an item that cannot be a clip: an entity, a region or page, or a whole asset whose duration is not known. |
| `maxClips` | Max Clips | `number (integer)` | config | `999` |  | The most clips the list may hold (1-5000). More fails the step. A CMX3600 list holds at most 999. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-16 | feature | Initial release. Turns assets and asset segments (a collection's items, a lane's rows |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
