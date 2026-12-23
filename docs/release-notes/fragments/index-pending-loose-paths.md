- **search:** The loose-value paths of a per-file block (`_loose` and `_loose_text`, for
  example on `technical.video`) no longer stay "Pending" on the Index tab for ever. When a
  block's named fields were already in the index, these two paths had no start time, so they
  were never backfilled and never looked at again. They now carry the block's publish time,
  and the index reconcile revisits any pending path that is mapped. The next reconcile run
  moves them to "Applied".
