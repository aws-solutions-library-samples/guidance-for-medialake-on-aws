/**
 * Representation-purpose vocabulary and display helpers.
 *
 * Lives in `shared/` because several features need the SAME labels: the
 * asset-detail Files deck names its decks from purposes, the pipelines
 * produced-asset chips name the artifact a run registered, and the workflow
 * canvas offers them as options on the Representation Register node. If those
 * drifted, the same representation would read as "Viewing Proxy" on one screen
 * and something else on the other — exactly the mismatch that makes a cross-link
 * feel broken.
 *
 * A purpose is `type/subtype` — `proxy/viewing`, `still/thumbnail`,
 * `source/original`. The registry is `backend/src/assets/domain/purposes.py` and
 * these values MUST match it: the resolver refuses anything it does not know, so
 * an extra entry here produces a pipeline that deploys and then fails at its first
 * resolve.
 *
 * Labels are Title Case, matching what the previous derived helper produced, so
 * existing deck headings and chips keep their appearance.
 *
 * Labels are an explicit MAP rather than derived from the value. A derivation was
 * tried and abandoned: reading subtype-then-type gives "Viewing Proxy" and
 * "Audio Stem" correctly but also "Original Source", "Thumbnail Still" and
 * "Caption Text". A short closed list does not need a rule that is right two
 * thirds of the time.
 */

/** The `source/original` purpose: the bytes exactly as ingested. */
export const SOURCE_ORIGINAL = 'source/original';

/**
 * Every registered purpose, in display order, with its human label.
 *
 * Order matters: it is the order of the picker on the Representation Register
 * node, and it mirrors the declaration order of the backend registry (which is
 * also its preference order when a node's `accepts` list is resolved).
 */
export const PURPOSE_LABELS: ReadonlyArray<readonly [purpose: string, label: string]> = [
  [SOURCE_ORIGINAL, 'Original'],
  ['master/preservation', 'Master'],
  ['master/mezzanine', 'Mezzanine'],
  ['master/audio', 'Audio Master'],
  ['proxy/viewing', 'Viewing Proxy'],
  ['proxy/editing', 'Editing Proxy'],
  ['proxy/web', 'Web Preview'],
  ['proxy/audio', 'Audio Proxy'],
  ['proxy/reframe', 'Reframed Copy'],
  ['stem/audio', 'Audio Stem'],
  ['still/poster', 'Poster'],
  ['still/thumbnail', 'Thumbnail'],
  ['still/filmstrip', 'Scrub Filmstrip'],
  ['text/caption', 'Caption'],
  ['text/transcript', 'Transcript'],
  ['analysis/speech', 'Speech Analysis Audio'],
  ['analysis/audio', 'Analysis Audio'],
];

const LABEL_BY_PURPOSE = new Map(PURPOSE_LABELS);

/** Split a purpose into its type and subtype. Subtype is `''` for a bare type. */
export function splitPurpose(purpose: string): { type: string; subtype: string } {
  const [type = '', subtype = ''] = purpose.split('/', 2);
  return { type, subtype };
}

/**
 * The display label for a purpose: `proxy/viewing` → `Viewing proxy`.
 *
 * An unregistered purpose is title-cased as a last resort rather than rendered
 * blank, so a value the backend has added but the frontend has not yet learned
 * still reads as something. It will look slightly wrong, which is the point — a
 * blank label looks like a bug in the page instead of a gap in this list.
 */
export function humanizePurpose(purpose: string): string {
  const known = LABEL_BY_PURPOSE.get(purpose);
  if (known) return known;
  if (!purpose) return '';
  return purpose
    .split(/[/_-]/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

/** Pick the display purpose: first non-`source/original`, else the first. */
export function displayPurpose(purposes: string[]): string {
  return purposes.find((p) => p !== SOURCE_ORIGINAL) ?? purposes[0] ?? '';
}

/**
 * The label for a representation, given its purposes.
 *
 * Returns an empty string when there are no purposes, so a caller can fall back
 * to the representation id rather than rendering a blank. An id is ugly but
 * honest; a blank chip is just broken.
 */
export function representationLabel(purposes: string[] | undefined): string {
  return humanizePurpose(displayPurpose(purposes ?? []));
}
