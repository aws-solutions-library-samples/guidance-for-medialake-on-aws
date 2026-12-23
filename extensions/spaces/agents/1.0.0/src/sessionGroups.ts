/**
 * The session list's rules, with no React in them: the date groups, the title search and the pin
 * set. `now` is passed in, so a test names the day.
 *
 * Days are the browser's local calendar days. A session's day is its `updatedAt`. A session with
 * no usable time is "older", never "today".
 */

export type GroupId = 'pinned' | 'today' | 'yesterday' | 'week' | 'older';

export interface GroupableSession {
  id: string;
  title: string;
  updatedAt?: number;
}

export interface SessionGroup<T extends GroupableSession> {
  id: GroupId;
  sessions: T[];
}

const GROUP_ORDER: GroupId[] = ['pinned', 'today', 'yesterday', 'week', 'older'];

/** The most sessions a person can pin; the item stays far below the server's 16 KB. */
export const MAX_PINS = 50;

const usable = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;

const startOfDay = (time: number): number => {
  const d = new Date(time);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
};

/** Whole local calendar days from `time` to `now`; 0 is today, negative is the future. */
function daysAgo(time: number, now: number): number {
  const a = startOfDay(now);
  const b = startOfDay(time);
  // Round, not floor: a day with a daylight-saving change is 23 or 25 hours long.
  return Math.round((a - b) / (24 * 60 * 60 * 1000));
}

function dayGroup(updatedAt: unknown, now: number): Exclude<GroupId, 'pinned'> {
  const time = usable(updatedAt);
  if (time === null) return 'older';
  const days = daysAgo(time, now);
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  if (days <= 7) return 'week';
  return 'older';
}

/**
 * The list to show: pinned first, then by day, each group newest first, empty groups left out.
 * `query` filters by title (case-insensitive, plain text); a pinned session that does not match
 * is left out too. `pins` may name sessions that no longer exist; those show nothing.
 */
export function groupSessions<T extends GroupableSession>(
  sessions: readonly T[],
  pins: readonly string[],
  now: number,
  query: string
): SessionGroup<T>[] {
  const needle = query.trim().toLowerCase();
  const pinned = new Set(pins);
  const buckets = new Map<GroupId, T[]>(GROUP_ORDER.map((id) => [id, []]));
  for (const session of sessions) {
    if (needle && !session.title.toLowerCase().includes(needle)) continue;
    const id = pinned.has(session.id) ? 'pinned' : dayGroup(session.updatedAt, now);
    buckets.get(id)!.push(session);
  }
  const newest = (a: T, b: T) => (usable(b.updatedAt) ?? 0) - (usable(a.updatedAt) ?? 0);
  return GROUP_ORDER.flatMap((id) => {
    const list = buckets.get(id)!;
    // Array.prototype.sort is stable: equal times keep the store's order.
    return list.length ? [{ id, sessions: [...list].sort(newest) }] : [];
  });
}

/** The stored pin item, read defensively: anything but an array of ids is no pins. */
export function readPins(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  for (const item of value) {
    if (typeof item === 'string' && item && !seen.has(item)) seen.add(item);
    if (seen.size >= MAX_PINS) break;
  }
  return [...seen];
}

/** The pins after a toggle: pinned goes to the front, unpinned goes out. Null at the cap. */
export function togglePin(pins: readonly string[], id: string): string[] | null {
  if (pins.includes(id)) return pins.filter((p) => p !== id);
  if (pins.length >= MAX_PINS) return null;
  return [id, ...pins];
}

/** The pins without a deleted session; null when it was not pinned (nothing to write). */
export function prunePin(pins: readonly string[], id: string): string[] | null {
  return pins.includes(id) ? pins.filter((p) => p !== id) : null;
}
