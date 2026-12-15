# Read Edit Decision List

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
