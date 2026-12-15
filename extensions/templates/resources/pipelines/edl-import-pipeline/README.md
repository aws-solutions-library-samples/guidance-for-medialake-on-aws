# Import Edit Decision List

Run on a cut — the conformed video — with its CMX3600 EDL's asset id in the run form:

1. **Read Edit Decision List** (`edl-parse`) reads the list at the frame rate you choose
   (drop frame comes from the list's `FCM` line), finds each event's source asset by its
   clip name, then its file name, then its reel, and makes the cut's `DERIVED_FROM` edges
   from this EDL exactly the sources it names.

Each source clip gets one edge, whose metadata lists every event that uses it: its record
range on the cut (milliseconds from the cut's first frame) and its source range in the
clip's own timecode. Set **Cut start timecode** when the cut's first frame is not the list's
earliest event (`01:00:00:00` is common).

Names no asset carries — or a reel shared by several clips — are reported in the run output
with the reason, never guessed. Registration records every original's `filename` and
`clip-name`; a `reel`, or those two for a clip registered before they were recorded, are
added through `PUT /assets/{assetId}/identifiers`. Re-running the same list changes nothing;
running a re-cut's list retires the sources it no longer uses. Ships in the OMC Narrative
Package.
