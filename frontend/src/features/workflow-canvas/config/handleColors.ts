/**
 * Data-type colours for ports and the connections that leave them.
 *
 * These are a DIFFERENT register from `categoryColors`: category says "what kind
 * of node this is" (the accent rail), type says "what flows through this port"
 * (the handle and the edge). The two palettes used to share hex values for nine
 * pairs, so a colour could not tell you which dimension it meant. Categories
 * keep the saturated 500/600 tones; types use the lighter 300 tones of the same
 * hue families.
 *
 * ## Why families rather than one colour per type
 *
 * The shipped node manifests declare **44 distinct port types** — not the 14 the
 * UI originally knew about. Everything the UI did not recognise fell through to
 * the `data` colour, so `s3_uri` (34 uses), `async_job_handle`, `component`,
 * `manifest`, every `face_*` analysis payload and ~30 others all rendered as
 * "data" yellow. That is why a well-typed graph still looked monochrome.
 *
 * 44 colours would be unreadable, so types are classified into families that a
 * viewer can actually hold in their head: the media essences stay individually
 * distinct (video / audio / image), and the rest group by what they mean —
 * textual payloads, structured metadata, locations and references, async job
 * control, and analysis results.
 *
 * An unrecognised type resolves to the neutral `any` grey, NOT to `data`: a typo
 * or a brand-new type should look unknown rather than quietly claim to be
 * structured data.
 *
 * Type is also always available as TEXT on the port label, so colour here stays
 * decorative and never becomes a colour-only signal (WCAG 2.1 AA).
 */

/** The colour families a port type can belong to. */
export type DataTypeFamily =
  | 'video'
  | 'audio'
  | 'image'
  | 'text'
  | 'structured'
  | 'reference'
  | 'job'
  | 'analysis'
  | 'error'
  | 'any';

/** One colour per family (light 300 tones; `error` stays saturated). */
export const familyColors: Record<DataTypeFamily, string> = {
  video: '#fca5a5', // Red-300
  audio: '#c4b5fd', // Violet-300
  image: '#f9a8d4', // Pink-300
  text: '#67e8f9', // Cyan-300 — textual payloads (text, json, document)
  structured: '#fde047', // Yellow-300 — data, metadata, manifests, rep sets
  reference: '#5eead4', // Teal-300 — locations & handles to things (s3_uri, model)
  job: '#fdba74', // Orange-300 — async job control
  analysis: '#f0abfc', // Fuchsia-300 — detections, clusters, decisions
  // A failure port must not read as one more pastel payload type.
  error: '#dc2626', // Red-600
  any: '#9ca3af', // Gray-400 — also the honest fallback for unknown types
};

/**
 * Explicit type → family map, built from the types the shipped manifests
 * actually declare. Anything absent resolves to `any` (see {@link dataTypeFamily}).
 */
const TYPE_FAMILY: Record<string, DataTypeFamily> = {
  // Media essences — kept individually distinct, they are the ones operators
  // trace across a graph.
  video: 'video',
  audio: 'audio',
  image: 'image',
  media: 'video',

  // Textual payloads.
  text: 'text',
  json: 'text',
  document: 'text',

  // Structured data / metadata / descriptive records.
  data: 'structured',
  metadata: 'structured',
  asset_metadata: 'structured',
  media_metadata: 'structured',
  image_metadata: 'structured',
  entity_metadata: 'structured',
  manifest: 'structured',
  representation: 'structured',
  representation_set: 'structured',
  segment_rows: 'structured',

  // Locations and references — a pointer to bytes or to another record.
  s3_uri: 'reference',
  component: 'reference',
  artifact: 'reference',
  model: 'reference',
  entity_ref: 'reference',
  entity_match: 'reference',
  asset_relationship: 'reference',
  entity_relationship: 'reference',
  vector: 'reference',
  file: 'reference',

  // Async job control (submit → wait → read).
  async_job_handle: 'job',
  async_job_result: 'job',
  async_job_completion: 'job',
  trigger: 'job',

  // Analysis output — detections, clusters, overlays, decisions.
  face_candidates: 'analysis',
  face_detections: 'analysis',
  face_clusters: 'analysis',
  face_appearances: 'analysis',
  face_tracks: 'analysis',
  face_identity_overlay: 'analysis',
  face_probe_window: 'analysis',
  face_probe_plan: 'analysis',
  identity_overlay: 'analysis',
  review_decision: 'analysis',
  shot_embeddings: 'analysis',
  shot_embed_plan: 'analysis',
  shot_lane: 'analysis',
  email_result: 'analysis',

  error: 'error',
  any: 'any',

  // Generic port roles (legacy local vocabulary, not manifest types).
  input: 'any',
  output: 'any',
};

/** The family a port type belongs to; unknown types are `any`, never `data`. */
export function dataTypeFamily(type: string | undefined | null): DataTypeFamily {
  if (!type) return 'any';
  return TYPE_FAMILY[type] ?? 'any';
}

/**
 * Colour for a port type. Accepts any manifest string (the manifests use ~44
 * types, far more than the local HandleType union), resolving through the
 * family map.
 */
export const getHandleColor = (type: string | undefined | null): string => {
  return familyColors[dataTypeFamily(type)];
};

/**
 * Back-compat alias. Previously a flat `Record<HandleType, string>`; kept as the
 * per-family palette so existing imports resolve to a real colour.
 */
export const handleColors = familyColors;
