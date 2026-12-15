# Read Edit Decision List

`edl-parse` · latest **1.0.0** · runs as `lambda`

> Reads a CMX3600 EDL, finds each event's source asset by clip name, file name or reel, and makes the cut's DERIVED_FROM edges from that list exactly the sources it names.

Reads a CMX3600 edit decision list and records which source assets a cut is made of, as the
cut's `DERIVED_FROM` edges — so the graph can walk from a cut to the takes in it, and from a
take to the production scene it was shot for.

- **Found by what the list calls them.** Each event's source is looked up by its clip name
  (`* FROM CLIP NAME`, `* TO CLIP NAME`), then its file (`* SOURCE FILE`), then its reel,
  through the Asset Service's identifier lookup. Every original is registered with its
  `filename` and `clip-name`; reels, tapes and other names are added with
  `PUT /assets/{id}/identifiers`.
- **One edge per source**, carrying every event that uses it: the event number, track, edit
  type, its record range on the cut (from the cut's first frame — **Cut Start Timecode**, or
  the list's earliest record-in) and its source range in the source's own timecode, in
  milliseconds; an `M2` speed change rides along as a factor.
- **The list owns its edges.** They are written as one set with the EDL as producer: an
  import of the same list changes nothing, an import of a re-cut retires the sources it no
  longer uses, and other lists' edges and hand-made ones are never touched.
- **Nothing is guessed.** A name no asset carries, or one several assets share (a reel is a
  whole camera roll), leaves the event unresolved and listed with its reason. Black (`BL`)
  has no source.

Timecode is read at **Frame Rate**; drop frame comes from the list's `FCM` line. AAF is not
read.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The upstream step. The EDL is located by EDL Asset ID and the cut by Cut Asset ID (or the run's subject), so this wire only orders the step. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `sources` |  | What the list said and what was written: output.summary counts events, resolved and unresolved events and sources; output.set is the change to the cut's DERIVED_FROM edges; output.unresolved lists events no single asset matched, each with its reason. |
| `failure` |  | No EDL or cut, a list this reader cannot read, more sources than one set holds, or the Asset Service refused the write. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `asset_id` | Cut Asset ID | `text` | config | `` |  | The cut the EDL describes. Defaults to the run's single subject. |
| `edl_asset_id` | EDL Asset ID | `text` | config | `` |  | The CMX3600 EDL asset to read — normally a run form value. |
| `frame_rate` | Frame Rate | `select` | config | `24` |  | The rate the list's timecode counts at. Drop frame is read from the list's FCM line (it exists only at 29.97 and 59.94). |
| `record_start` | Cut Start Timecode | `text` | config | `` |  | The record timecode of the cut's first frame (01:00:00:00 is common). Leave blank to use the list's earliest record-in. |
| `write_mode` | Write | `select` | config | `write` |  | write replaces the cut's DERIVED_FROM edges from this EDL; dry_run reports what it would write and changes nothing. |
| `max_source_bytes` | Max EDL Size (bytes) | `number (integer)` | config | `5000000` |  | Refuse a list larger than this. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-10-14 | feature | First release. Reads a CMX3600 edit decision list |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
