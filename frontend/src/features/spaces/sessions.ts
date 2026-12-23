/**
 * The one list of sessions: saved places and Agents chats, merged, checked, with hidden rows
 * removed. The launcher and the "All sessions" view both read only this.
 */
import { newestFirst, usableTime } from './launcherTime';
import { readPlace, placeHref, placeIsFresh, type Place } from './places';
import { spaceHref } from './paths';

export const AGENTS_SPACE_ID = 'agents';
/** The launcher shows this many rows. */
export const LAUNCHER_ROWS = 4;

export interface ChatLike {
  id: string;
  title: string;
  updatedAt: unknown;
  messageCount?: number;
  preview?: string;
}

export type SessionRow =
  | { kind: 'place'; key: string; spaceId: string; href: string; at: number; place: Place }
  | { kind: 'chat'; key: string; spaceId: string; href: string; at: unknown; chat: ChatLike };

/**
 * One spelling of a Space address, so the same address compares equal: no trailing slash, each
 * segment decoded, and the `/s/<id>` part without case (the router matches it without case).
 * The chat id keeps its case.
 */
function canonical(path: string): string {
  const segments = (path.replace(/\/+$/, '') || '/').split('/').map((segment) => {
    try {
      return decodeURIComponent(segment);
    } catch {
      return segment;
    }
  });
  return segments.map((segment, i) => (i <= 2 ? segment.toLowerCase() : segment)).join('/');
}

/**
 * Places and chats as one list, newest first.
 *
 * - A stored row that fails `readPlace` is skipped.
 * - A place of a Space the user cannot open, or older than 90 days, is hidden.
 * - A place whose path is a listed chat's path is not shown twice: the chat row stays, and its
 *   time is the later of the chat's own time and the time the user left it (the place's time).
 * - Chats are listed only when the user can open Agents.
 */
export function mergeSessions(input: {
  stored: ReadonlyArray<{ key: string; value: unknown }> | undefined;
  chats: readonly ChatLike[];
  openable: readonly string[];
  now: number;
}): SessionRow[] {
  const { stored, chats, openable, now } = input;
  const canOpenAgents = openable.includes(AGENTS_SPACE_ID);
  const listed = new Set(chats.map((chat) => canonical(spaceHref(AGENTS_SPACE_ID, chat.id))));
  // When the user last left each listed chat, from the Agents place. A time after `now` (clock
  // skew) counts as now, so it cannot pin a chat to the top.
  const leftAt = new Map<string, number>();
  const placeRows: SessionRow[] = [];
  for (const item of stored ?? []) {
    const place = readPlace(item.key, item.value);
    if (!place) continue;
    if (!openable.includes(place.spaceId) || !placeIsFresh(place, now)) continue;
    if (canOpenAgents && place.spaceId === AGENTS_SPACE_ID && listed.has(canonical(place.path))) {
      leftAt.set(canonical(place.path), Math.min(place.at, now));
      continue;
    }
    placeRows.push({
      kind: 'place',
      key: `place:${place.spaceId}`,
      spaceId: place.spaceId,
      href: placeHref(place),
      at: place.at,
      place,
    });
  }
  const chatRows: SessionRow[] = canOpenAgents
    ? chats.map((chat) => {
        const href = spaceHref(AGENTS_SPACE_ID, chat.id);
        const left = leftAt.get(canonical(href));
        const own = usableTime(chat.updatedAt);
        // The chat's own time, unless the user left it later (or its own time is no time).
        const at = left !== undefined && (own === null || left > own) ? left : chat.updatedAt;
        return { kind: 'chat', key: `chat:${chat.id}`, spaceId: AGENTS_SPACE_ID, href, at, chat };
      })
    : [];
  return [...chatRows, ...placeRows].sort((a, b) => newestFirst(a.at, b.at));
}

/**
 * The launcher's rows: the newest `limit`. When any place outside Agents exists, the newest of
 * them is one of the rows, so chats cannot push every place off the list.
 */
export function launcherRows(rows: readonly SessionRow[], limit = LAUNCHER_ROWS): SessionRow[] {
  const top = rows.slice(0, limit);
  const outside = rows.find((r) => r.kind === 'place' && r.spaceId !== AGENTS_SPACE_ID);
  if (!outside || top.includes(outside)) return top;
  return [...top.slice(0, limit - 1), outside];
}
