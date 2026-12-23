# Write Edit Decision List

Writes a clip list as a CMX3600 edit decision list: one cut per clip, laid end to end
from the record start. The peer of **Read Edit Decision List**, which reads one.

```text
TITLE: Selects Day 4
FCM: NON-DROP FRAME

001  A001     V     C        14:10:00:00 14:10:05:00 01:00:00:00 01:00:05:00
* FROM CLIP NAME: A001C003
* SOURCE FILE: A001C003.MOV
002  AX       V     C        00:00:12:00 00:00:15:12 01:00:05:00 01:00:08:12
* FROM CLIP NAME: Interview wide
```

## What it reads

Clips, in cut order: **Build Clip List**'s `clips` by default, or a JSON list in
**Clips**. Each clip has a `name` and a range on its source in milliseconds
(`source_start_ms`, `source_end_ms`), and may have `source_timecode`, `reel` and
`source_file`.

## What it writes

- **One event per clip**, all on **Track**, all cuts.
- **Source in and out** are the clip's range added to its source timecode. A clip with no
  source timecode is written from `00:00:00:00`; `clips_without_source_timecode` counts
  them.
- **Record in and out** run end to end from **Record Start Timecode**. A clip's length is
  counted in whole frames once, so the cut has no gap and no overlap.
- **Reel.** A reel of up to eight letters, digits or underscores is written as it is. Any
  other, and a clip with none, is written `AX` and found by its clip name.
- **`* FROM CLIP NAME`** on every event, and **`* SOURCE FILE`** when the file is known.
- Timecode at **Frame Rate**; **Drop Frame** at 29.97 and 59.94 only.

The file is saved under the run (`uri`, `bucket`, `key`), named from the title. It is not
registered as an asset. A list under 32 KB is also in the output as `text`. To hand
someone the file, wire **Presign URL** after it with **Source URI**
`{{nodes.<alias>.output.uri}}`, or **Send Email** with that URI as an attachment.

## Nothing is guessed

The step fails, naming the clip, when:

- there are no clips, or more than 999 (a CMX3600 list numbers three digits);
- a clip has no name, or its range is empty or reversed;
- a source timecode is not one at the frame rate (a `:29` frame on a 25 list);
- the cut would run past `23:59:59`.

## Limits

Cuts only: no dissolves, wipes or speed changes. One track. AAF and OTIO are not written.
