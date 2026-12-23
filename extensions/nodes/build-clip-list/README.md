# Build Clip List

Turns assets and asset segments into an ordered list of clips: what an editor calls each
one, which part of its source it is, and where it lands when the clips are laid end to
end. **Write Edit Decision List** writes the result as an EDL.

```text
List Collection Items  ->  Build Clip List  ->  Write Edit Decision List  ->  Presign URL
```

## What it reads

Items, the way the collection steps read them:

- a collection's items (wire **List Collection Items**; `items` is read by default);
- a lane's rows with a start and end in seconds (shots, scenes, transcript sentences), as
  parts of the run's subject asset or of the `assetId` each row names;
- asset ids, references, or a JSON list in **Items**.

A whole asset becomes one clip from its first frame to its duration. A timed segment
becomes a clip of that range, cut to the asset's own end.

## Where a clip's facts come from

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

## Source timecode

An EDL places a source by its own timecode. Media Lake does not read a file's embedded
timecode at ingest, so an asset only has one when something wrote it into its metadata:
`timecodeStart` in the `technical.video` block (a frame index at a rate, written out at
that rate, with drop frame at 29.97 and 59.94), or a timecode written as `HH:MM:SS:FF`
under `timecodeStart` or `startTimecode` in any other block. For every other asset the
clip has no source timecode, and the EDL is written from `00:00:00:00`. That conforms a source whose timecode starts at zero and misplaces one
that does not. `summary.without_source_timecode` counts those clips, and each clip says
where its timecode came from (`source_timecode_from`: `asset`, `default` or `none`).

## Nothing is guessed

These cannot be clips, and are listed under `skipped` with the reason:

- an entity (it has no media);
- a region, a page range or a single instant (not a time range);
- a whole asset whose duration is not known (it has no end);
- a segment that starts past its asset's end.

Set **On Unusable Item** to *Fail the step* to stop instead. A step with no usable item at
all always fails.

## Order and handles

**Order** keeps the items' own order (a collection's order is the cut order), or sorts by
asset then time, or by clip name. **Handles** keeps extra media on each side of a
segment, cut to the asset's start and end.

## Who the step acts as

This step reads assets, not collections, so it acts as the pipeline. The collection step
before it decides which collection the run may read.
