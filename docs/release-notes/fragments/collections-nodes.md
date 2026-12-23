- **nodes:** A new **Collections** node category reads and changes collections from a pipeline:
  Get, List, Create, Update (name, description and metadata, by merge, replace or key removal) and
  Delete Collection, and List, Add, Update (move, or give a segment a new range) and Remove
  Collection Items. Items can be assets, asset segments or entities, and a lane of shots or
  scenes can be wired straight into Add Collection Items. Create Collection does not retry, because
  the API has no idempotency key.
- **pipelines:** A collection step acts as one identity, chosen in this order: the signed-in person
  who started the run; the pipeline's new optional **Run as** user or team; or the pipeline itself.
  A run a person starts can change any collection that person can, and the bin launch step says so
  for a pipeline that writes collections. The pipeline itself can read, change and delete
  collections that are shared with everyone, and no others; what it creates is owned by the tenant
  and shared with everyone as editor. A pipeline is never a Collections tenant admin. Other steps
  are unchanged.
- **pipelines:** **Run as** is set in the pipeline editor. You can name yourself, a team's admin can
  name the team, and a tenant admin can name anyone. While it is set, only those people can change
  the steps or variables, roll back, promote or deploy; anyone who can edit can clear it. A change,
  including a clear, applies as soon as it is saved, with no deploy, in runs that are already
  under way too. A clone does not copy it.
- **nodes:** Two new nodes make an edit decision list from a collection, a lane or a list of
  assets. **Build Clip List** turns assets and timed segments into ordered clips, named by each
  asset's clip name, file or title, with its reel and start timecode where the asset carries them.
  **Write Edit Decision List** writes the clips as a CMX3600 EDL, one cut per clip, at nine frame
  rates with drop frame at 29.97 and 59.94, and saves it under the run. Read Edit Decision List
  reads the result back to the same ranges. Media Lake does not read a file's embedded timecode at
  ingest, so a source with no start timecode in its metadata is written from `00:00:00:00`; the
  output counts those clips. Cuts only, one track; AAF and OTIO are not written.
