/**
 * Pure helpers for the Files version decks.
 */

import {
  coerceFieldNumber,
  formatBytes,
  formatFieldValue,
  humanizeFieldLabel,
  formatOfKey,
  type FormatSource,
} from '@/shared/utils/fieldValue';
import { displayPurpose, humanizePurpose } from '@/shared/utils/purpose';
import { formatTimecode } from '@/shared/utils/format';

// The purpose helpers moved to `shared/` so the pipelines produced-asset chips
// label a representation identically to its deck here. Re-exported so the deck's
// existing importers (and its tests) keep one import site.
export { displayPurpose, humanizePurpose };

/**
 * A stem representation's stem name (`vocals`, `dialogue`, `music_fx`), when its
 * technical map carries one. Every stem shares the `stem/audio` purpose, so this
 * is the only thing that tells one stem's deck from another's.
 */
export function stemName(technical: Record<string, unknown> | undefined): string | null {
  const stem = technical?.stem;
  return typeof stem === 'string' && stem.trim() ? stem.trim() : null;
}

/**
 * A reframed representation's aspect ratio (`9:16`, `1:1`), when its technical
 * map carries one. Every social rendition shares the `proxy/reframe` purpose, so
 * the ratio is what tells one deck from another — the same job the stem name does
 * for `stem/audio`. Accepts the catalog key (`9x16`) and renders it as `9:16`.
 */
export function reframeRatio(technical: Record<string, unknown> | undefined): string | null {
  const reframe = technical?.reframe;
  const raw =
    reframe && typeof reframe === 'object' && 'aspectRatio' in reframe
      ? (reframe as { aspectRatio?: unknown }).aspectRatio
      : technical?.aspectRatio;
  if (typeof raw !== 'string' || !raw.trim()) return null;
  return raw.trim().replace('x', ':');
}

/**
 * The window a reframed rendition was cut to (`00:03–00:05`), when it came from a
 * segment rather than the whole asset (`technical.reframe.clip`, register-renditions
 * 1.0.1). Without it a 2-second clip and the whole-asset rendition of the same ratio
 * were two decks that read exactly the same, told apart only by file size. Shown as
 * a `Clip 00:03–00:05` pill on the deck's state row.
 */
export function reframeClipWindow(technical: Record<string, unknown> | undefined): string | null {
  const reframe = technical?.reframe;
  const clip =
    reframe && typeof reframe === 'object' && 'clip' in reframe
      ? (reframe as { clip?: unknown }).clip
      : undefined;
  if (!clip || typeof clip !== 'object') return null;
  const { startMs, endMs } = clip as { startMs?: unknown; endMs?: unknown };
  // The asset read path hands DynamoDB numbers back as strings ("6000"), as it does
  // for `height`; accept both forms.
  const start = coerceFieldNumber(startMs);
  const end = coerceFieldNumber(endMs);
  if (start === null || end === null || end <= start) return null;
  return `${formatTimecode(start)}–${formatTimecode(end)}`;
}

/**
 * The deck title: the humanized purpose, plus the stem name on a stem deck
 * (`Audio Stem · vocals`) or the ratio on a reframed deck (`Reframed Copy · 9:16`).
 * Without the qualifier every deck of a separation read "Audio Stem", and every
 * social rendition would read "Reframed Copy". A segment rendition's window is NOT
 * in the title: the identity row never wraps and a 300 px rail truncated it away.
 * It is a pill on the state row instead (`reframeClipWindow`).
 */
export function deckName(
  purposes: string[],
  technical: Record<string, unknown> | undefined
): string {
  const name = humanizePurpose(displayPurpose(purposes));
  const qualifier = stemName(technical) ?? reframeRatio(technical);
  return qualifier ? `${name} · ${qualifier}` : name;
}

/**
 * A byte count for the deck's identity row, which never wraps and gives the title
 * only what the size leaves it: `507.73 KB` pushed "Reframed Copy · 9:16" to
 * "Reframed Copy · …" in the 300 px rail, hiding the ratio that tells one reframed
 * deck from another. Three significant figures (`508 KB`, `2.5 MB`, `1.32 MB`) say
 * as much at a glance; the exact size stays in the spec grid.
 */
export function compactBytes(bytes: number): string {
  const full = formatBytes(bytes);
  const match = /^(-?)(\d+(?:\.\d+)?) (\w+)$/.exec(full);
  if (!match) return full;
  const [, sign, number, unit] = match;
  const value = Number(number);
  const digits = Math.max(0, 3 - String(Math.trunc(value)).length);
  const rounded = digits > 0 ? value.toFixed(digits).replace(/\.?0+$/, '') : value.toFixed(0);
  return `${sign}${rounded} ${unit}`;
}

/**
 * Spec-grid entries from a technical map (every primitive value).
 *
 * Every entry is returned: the grid used to stop at the first six, and the rest of
 * a representation's technical block was never shown anywhere.
 *
 * A raw probe key has no catalog field, so no type and no unit: its value is shown by its
 * runtime type (booleans as Yes or No, numbers grouped, text as written) and its label is the
 * humanized key. A number that should read as a size or a bit rate belongs in a governed
 * field with a unit, not in a guess from the key's name.
 */
export function specEntries(
  technical: Record<string, unknown> | undefined,
  /** Keys the deck already shows elsewhere (the stem name in its title). */
  omit: readonly string[] = [],
  /**
   * Where a key's format comes from, most specific first: the representation's own
   * `technicalFormats`, then the `technical.*` blocks (`useNamespaceFormats`).
   */
  sources: readonly FormatSource[] = []
): Array<[string, string]> {
  if (!technical) return [];
  return Object.entries(technical)
    .filter(([key, v]) => !omit.includes(key) && ['string', 'number', 'boolean'].includes(typeof v))
    .map(([key, value]): [string, string] => [
      humanizeFieldLabel(key),
      formatFieldValue(value, formatOfKey(key, ...sources)),
    ]);
}

/** The namespace prefix of the blocks that name a rendition's technical fields. */
export const TECHNICAL_PREFIX = 'technical.';

/**
 * Which representation the ▶ In player pill belongs on.
 *
 * A file loaded from the Files panel wins over the purpose-resolved viewing proxy, because
 * the pill answers "what am I looking at" and the loaded file is what the player is actually
 * on. Named rather than inlined as a `??` chain because getting it the wrong way round is
 * silent and confidently wrong: the pill sat on the Viewing Proxy deck while a separated stem
 * was playing, which is worse than showing no pill at all — a reader trusts it and looks at
 * the wrong deck's metadata.
 *
 * Returns null when neither is known, so no deck claims the player.
 */
export function inPlayerRepresentationId(
  selectedRepresentationId: string | null | undefined,
  resolvedRepresentationId: string | null | undefined
): string | null {
  return selectedRepresentationId || resolvedRepresentationId || null;
}

/**
 * Storage state of a representation's bytes, as the deck's tier pill shows it
 * (asset-storage-tiering spec, glossary): the storage tier (`online` / `nearline` /
 * `offline`), a readability state layered on top (`retrieving` / `retrieved`), and
 * `queued` while a colder move waits for the lifecycle rule.
 */
export type DeckStorageTier =
  'online' | 'nearline' | 'offline' | 'retrieving' | 'retrieved' | 'queued';

const OFFLINE_CLASSES = new Set(['GLACIER', 'DEEP_ARCHIVE']);
const NEARLINE_CLASSES = new Set(['GLACIER_IR', 'STANDARD_IA', 'ONEZONE_IA']);
const OFFLINE_ACCESS_TIERS = new Set(['ARCHIVE_ACCESS', 'DEEP_ARCHIVE_ACCESS']);

/** The classification of ONE location (the same reading the asset service makes). */
export function locationStorageTier(loc: {
  storageClass?: string | null;
  storageStatus?: string | null;
  accessTier?: string | null;
  tierTag?: string | null;
  restoreExpiry?: string | null;
}): DeckStorageTier {
  const cls = (loc.storageClass ?? '').toUpperCase();
  const status = loc.storageStatus ?? '';
  const offline =
    OFFLINE_CLASSES.has(cls) ||
    (cls === 'INTELLIGENT_TIERING' &&
      OFFLINE_ACCESS_TIERS.has((loc.accessTier ?? '').toUpperCase())) ||
    status.startsWith('restore_');
  if (offline) {
    if (status === 'restore_initiated') return 'retrieving';
    if (status === 'restore_completed') {
      const expiry = loc.restoreExpiry ? Date.parse(loc.restoreExpiry) : NaN;
      if (Number.isNaN(expiry) || expiry > Date.now()) return 'retrieved';
    }
    return 'offline';
  }
  if (loc.tierTag && loc.tierTag.toUpperCase() !== cls) return 'queued';
  return NEARLINE_CLASSES.has(cls) ? 'nearline' : 'online';
}

/**
 * The locations a component's bytes can be read from. The Original (`origin: 'external'`)
 * is where the file lives in the system it was copied from: a record only, never played,
 * downloaded, tiered or read. Every path that acts on a location takes its list through
 * here, so an Original that reached `locations` by any route is still left out.
 */
export function byteLocations<L extends { origin?: string }>(
  locations: readonly L[] | undefined
): L[] {
  return (locations ?? []).filter((loc) => loc.origin !== 'external');
}

/**
 * The worst storage state across a representation's locations: an offline file is
 * offline everywhere, whatever the other copies say.
 */
export function deckStorageTier(rep: {
  effectiveStorageStatus?: string | null;
  components?: Array<{
    locations: Array<{
      origin?: string;
      storageClass?: string | null;
      storageStatus?: string | null;
      accessTier?: string | null;
      tierTag?: string | null;
      restoreExpiry?: string | null;
    }>;
  }>;
}): DeckStorageTier {
  const locations = (rep.components ?? []).flatMap((c) => byteLocations(c.locations));
  const rank: Record<DeckStorageTier, number> = {
    online: 0,
    nearline: 1,
    queued: 2,
    retrieved: 3,
    retrieving: 4,
    offline: 5,
  };
  let tier: DeckStorageTier = 'online';
  for (const loc of locations) {
    const candidate = locationStorageTier(loc);
    if (rank[candidate] > rank[tier]) tier = candidate;
  }
  return tier;
}

/** The state a rendition's deck reports: the provider's state, or `removed`. */
export type RenditionState = 'growing' | 'stopped' | 'descriptive' | 'removed';

interface RenditionLike {
  representationId: string;
  status?: string | null;
  sourceRendition?: {
    externalId: string;
    label?: string | null;
    state?: string | null;
    timerange?: Record<string, unknown> | null;
  } | null;
}

/** Whether a representation is a source rendition (it carries the provider's block). */
export function isRendition(rep: RenditionLike): boolean {
  return rep.sourceRendition != null;
}

/** How many characters of a provider id name a rendition that has no label. */
const SHORT_ID_LENGTH = 8;

/** A rendition's name on its deck: the provider's label, else its short external id. */
export function renditionName(rep: RenditionLike): string {
  const label = rep.sourceRendition?.label?.trim();
  if (label) return label;
  const externalId = rep.sourceRendition?.externalId ?? rep.representationId;
  return externalId.slice(0, SHORT_ID_LENGTH);
}

/** A rendition's state; a removed rendition reads `removed` whatever it last was. */
export function renditionState(rep: RenditionLike): RenditionState {
  if (rep.status === 'removed') return 'removed';
  const state = rep.sourceRendition?.state;
  if (state === 'growing' || state === 'descriptive') return state;
  return 'stopped';
}

/** A rendition's timerange end as a bigint (ns), or null when it holds no media. */
function renditionEnd(rep: RenditionLike): bigint | null {
  const end = rep.sourceRendition?.timerange?.end;
  if (typeof end !== 'string' && typeof end !== 'number') return null;
  try {
    return BigInt(end);
  } catch {
    return null;
  }
}

/**
 * The renditions group's order: the playing rendition, then growing ones, then by the
 * latest end, with removed renditions last. Stable for equal keys.
 */
export function orderRenditions<T extends RenditionLike>(
  reps: readonly T[],
  playingExternalId: string | null | undefined
): T[] {
  const rank = (rep: T): number => {
    if (rep.status === 'removed') return 3;
    if (playingExternalId && rep.sourceRendition?.externalId === playingExternalId) return 0;
    return renditionState(rep) === 'growing' ? 1 : 2;
  };
  return reps
    .map((rep, index) => ({ rep, index }))
    .sort((left, right) => {
      const byRank = rank(left.rep) - rank(right.rep);
      if (byRank !== 0) return byRank;
      const leftEnd = renditionEnd(left.rep);
      const rightEnd = renditionEnd(right.rep);
      if (leftEnd !== rightEnd) {
        if (leftEnd === null) return 1;
        if (rightEnd === null) return -1;
        return leftEnd > rightEnd ? -1 : 1;
      }
      return left.index - right.index;
    })
    .map(({ rep }) => rep);
}
