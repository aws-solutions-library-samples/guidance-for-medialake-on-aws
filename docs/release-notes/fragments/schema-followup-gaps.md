- **search:** A plain word now also searches the combined text of an asset, at a low weight, so
  it finds a word in a loose value of an open block (when the block's loose-text switch is on)
  and in a tenant's own searchable field. Before, only a quoted phrase did. A hit in a named
  field still ranks first.
- **pipelines:** A resumed run reads `running` as soon as the resume is accepted, with no error
  and no end time, and a run that then succeeds carries no error from the failed attempt. A late
  event of the first attempt can no longer flip the run back to failed.
- **assets:** A segment lane's row count stays equal to the rows a read returns after a write
  that failed part-way: the count now moves in the same transaction as each chunk. Split commits
  and held writes of a crowded chunk are staged in several items, like the chunk itself.
- **assets:** EXIF exposure time is stored as a fraction such as `1/250`. Before, the image
  tool's form `1 250` was stored as written.
- **indexes:** A block's index state shows a field as failed, with the reason, when its backfill
  has failed on two runs in a row. Before, such a field read "being applied" for ever.
- **templates:** The interview lanes carry the item's subject as `headline` on each row. Redeploy
  the installed interview pipelines to pick this up.
- **deploy:** The connector settings migration stack and an unused pipeline redeploy worker are
  removed. Environments are deployed fresh, so nothing moves older connector records.
