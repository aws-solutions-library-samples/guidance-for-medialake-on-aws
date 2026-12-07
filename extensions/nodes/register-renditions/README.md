# Register Renditions

Takes the reframed renditions `mediaconvert-submit` reports on its completion leg
(`outputs[]`: URI, aspect ratio, size, framing, codec), copies each one out of the pipeline
working bucket into the managed Derived bucket, and registers it. The copy is what makes a
rendition durable: the working bucket expires objects after the deployment's
`working_artifact_expiration_days`.

Two ways to register, chosen with `save_as`:

- **`representation`** (default) — each rendition becomes a `proxy/reframe` representation of
  the parent asset, with `technical.reframe` carrying the ratio, framing and crop, and a
  `derivedFrom` pointer at the source representation. The Files rail shows one deck per ratio
  ("Reframed Copy · 9:16"). Downloads and the batch zip select them by purpose.
- **`new_asset`** — each rendition is registered as its own asset (`source: pipeline`,
  title "{parent} — 9:16") with a `DERIVED_FROM` relationship to the parent, so it shows as a
  derived asset in the graph and can be searched, collected and shared on its own.

Input is the `representations` handle of the MediaConvert completion step; the node reads
`outputs[]`, `source_asset_id` and `source_representation_id` from it. Nothing to register is
not an error: a run whose job produced no reframed output returns an empty list.

Idempotent per run: the Derived key is addressed by `(asset, representation id, version)` and
the representation id is derived from the node run and the output index, so a retry overwrites
the same object and the asset service reaffirms the same representation.
