/**
 * A place: where a user left what they were doing in one Space. One item per Space under the
 * shell's own preferences, key `where:<spaceId>`, value `{ path, search, title, at }`.
 *
 * The recorder (`usePlaceRecorder`) is the only writer. Anything read back is untrusted: a
 * Space's own code can write any item of its user (`spaces-sdk/shell/preferences.ts`), so
 * `readPlace` checks the shape, the path, the Space and the title on every read and answers
 * null for a row that fails. It never throws.
 */
import { isValidRedirectUrl } from '@/features/auth/utils/redirectUrl';
import { isValidSpaceId } from '@/authorization/utils/spaceAccess';
import { CONSOLE_SPACE_ID, frameFor, spaceIdFromPath } from './paths';

export const PLACE_KEY_PREFIX = 'where:';
export const placeKey = (spaceId: string) => `${PLACE_KEY_PREFIX}${spaceId}`;

/** Query keys that carry a sign-in code, a token or a one-time action, never kept in a place. */
export const PLACE_DROPPED_KEYS: readonly string[] = [
  'code',
  'state',
  'token',
  'access_token',
  'id_token',
  'refresh_token',
  'download',
  'activity',
  'storageUri',
  'addNode',
];

/** The server refuses an item above this many bytes. */
export const PLACE_ITEM_MAX_BYTES = 16 * 1024;
export const PLACE_TITLE_MAX = 200;
/** A place older than this is hidden from the lists. Nothing deletes it. */
export const PLACE_MAX_AGE_MS = 90 * 24 * 60 * 60 * 1000;

/** The first path segment of a page, to its label key. A page not listed has no label. */
export const PAGE_LABEL_KEYS: Readonly<Record<string, string>> = {
  assets: 'SPACES.PAGE_ASSETS',
  collections: 'SPACES.PAGE_COLLECTIONS',
  search: 'SPACES.PAGE_SEARCH',
  workflows: 'SPACES.PAGE_PIPELINES',
  review: 'SPACES.PAGE_REVIEW',
  metadata: 'SPACES.PAGE_METADATA',
  entities: 'SPACES.PAGE_ENTITIES',
  settings: 'SPACES.PAGE_SETTINGS',
  platform: 'SPACES.PAGE_PLATFORM',
};

export interface Place {
  spaceId: string;
  /** The pathname, never a query or a hash. */
  path: string;
  /** Empty, or `?` and the kept query. */
  search: string;
  title: string;
  /** The browser's clock, epoch milliseconds, when the place was saved. */
  at: number;
}

export type StoredPlace = Pick<Place, 'path' | 'search' | 'title' | 'at'>;

// Control characters and the bidirectional overrides, which can make a title read as another.
// eslint-disable-next-line no-control-regex -- the point is to remove control characters
const CONTROL = /[\u0000-\u001f\u007f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

/** One line of text, no control characters, cut at the limit. */
export function cleanTitle(value: string): string {
  return value.replace(CONTROL, ' ').replace(/\s+/g, ' ').trim().slice(0, PLACE_TITLE_MAX);
}

/** The query without the dropped keys, as `?a=b` or ''. Keeps every other key as written. */
export function keptSearch(search: string): string {
  // Pairs are kept as written, so the address that reopens is the address the user had.
  const kept = search
    .replace(/^\?/, '')
    .split('&')
    .filter((pair) => {
      if (!pair) return false;
      const raw = pair.split('=')[0];
      let name = raw;
      try {
        name = decodeURIComponent(raw.replace(/\+/g, ' '));
      } catch {
        // A name that does not decode is kept as written; it cannot equal a dropped key.
      }
      return !PLACE_DROPPED_KEYS.includes(name);
    });
  return kept.length ? `?${kept.join('&')}` : '';
}

/** Which Space a path is the place of, or null for the shell frame and `/s/console/*`. */
export function placeSpaceOf(pathname: string): string | null {
  const frame = frameFor(pathname);
  if (frame === 'console') return CONSOLE_SPACE_ID;
  if (frame !== 'space') return null;
  const id = spaceIdFromPath(pathname);
  return id && id !== CONSOLE_SPACE_ID && isValidSpaceId(id) ? id : null;
}

/** The page label key of a path inside a Space, or null. */
export function pageLabelKey(spaceId: string, pathname: string): string | null {
  const inside = spaceId === CONSOLE_SPACE_ID ? pathname : pathname.replace(/^\/s\/[^/]*\/?/i, '/');
  const head = inside.split('/')[1]?.toLowerCase() ?? '';
  return Object.prototype.hasOwnProperty.call(PAGE_LABEL_KEYS, head) ? PAGE_LABEL_KEYS[head] : null;
}

const byteLength = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length;

/**
 * The item to store, or null when even the path alone does not fit. A title is cut first;
 * when the item is still too large the query goes and the path stays.
 */
export function buildStoredPlace(input: {
  pathname: string;
  search: string;
  title: string;
  at: number;
}): StoredPlace | null {
  const full: StoredPlace = {
    path: input.pathname,
    search: keptSearch(input.search),
    title: cleanTitle(input.title),
    at: input.at,
  };
  if (byteLength(full) <= PLACE_ITEM_MAX_BYTES) return full;
  const pathOnly = { ...full, search: '' };
  return byteLength(pathOnly) <= PLACE_ITEM_MAX_BYTES ? pathOnly : null;
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/** True when `path` is a same-site pathname that belongs to `spaceId`'s own address space. */
function pathBelongsTo(spaceId: string, path: string): boolean {
  if (path.includes('?') || path.includes('#') || path !== path.trim()) return false;
  // A dot segment (`..`, or `%2e%2e`) moves the address out of its own Space when the browser
  // opens it, whatever the raw string says.
  const dotted = path.split('/').some((segment) => {
    try {
      const decoded = decodeURIComponent(segment);
      return decoded === '.' || decoded === '..';
    } catch {
      return true;
    }
  });
  if (dotted) return false;
  // `isValidRedirectUrl` is read on the path alone: a query may hold `data:` and stay valid.
  if (!isValidRedirectUrl(path)) return false;
  return placeSpaceOf(path) === spaceId;
}

/**
 * One stored row as a place, or null when it fails any check: the key names a valid Space, the
 * value has the four fields with the right types, the path is a same-site path of that same
 * Space, the query is empty or `?...` with no hash, and the time is a usable number.
 */
export function readPlace(key: string, value: unknown): Place | null {
  if (!key.startsWith(PLACE_KEY_PREFIX)) return null;
  const spaceId = key.slice(PLACE_KEY_PREFIX.length);
  if (spaceId !== CONSOLE_SPACE_ID && !isValidSpaceId(spaceId)) return null;
  if (!isRecord(value)) return null;
  const { path, search, title, at } = value;
  if (typeof path !== 'string' || typeof search !== 'string' || typeof title !== 'string') {
    return null;
  }
  if (typeof at !== 'number' || !Number.isFinite(at) || at <= 0) return null;
  if (!pathBelongsTo(spaceId, path)) return null;
  if (search !== '' && (!search.startsWith('?') || search.includes('#'))) return null;
  if (search.length > PLACE_ITEM_MAX_BYTES) return null;
  return { spaceId, path, search: keptSearch(search), title: cleanTitle(title), at };
}

/** The address a place opens: its path and its kept query. */
export const placeHref = (place: Pick<Place, 'path' | 'search'>) => `${place.path}${place.search}`;

/** True while the place is within the age limit. A time in the future counts as now. */
export const placeIsFresh = (place: Pick<Place, 'at'>, now: number) =>
  now - place.at <= PLACE_MAX_AGE_MS;
