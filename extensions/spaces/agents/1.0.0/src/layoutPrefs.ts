/**
 * The Agents layout: panel widths, the viewport modes, and what the browser keeps.
 *
 * Kept in the browser only (`localStorage`), by user and tenant: widths, the rail, and the
 * sessions whose results panel the person closed. Nothing here goes to the server, so it never
 * spends one of the Space's 200 stored items per session. It holds numbers, one flag and session
 * ids: no content.
 *
 * Stored values are read defensively: another tab, an older build or a person with devtools can
 * leave anything there, and a bad value falls back to the default.
 */

export const SESSIONS_WIDTH = {
  min: 232,
  initial: 272,
  max: 360,
  rail: 56,
} as const;
export const RESULTS_WIDTH = {
  min: 360,
  initial: 480,
  maxFraction: 0.6,
} as const;

/** Under 768 px: one column, a drawer for the sessions, a full-screen results sheet. */
export const PHONE_MAX = 767;
/** Under 1280 px: a rail for the sessions and a results sheet over the chat. */
export const COMPACT_MAX = 1279;

export type ViewportMode = 'phone' | 'compact' | 'wide';

export function modeForWidth(width: number): ViewportMode {
  if (width <= PHONE_MAX) return 'phone';
  if (width <= COMPACT_MAX) return 'compact';
  return 'wide';
}

const finite = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);

export function clampSessionsWidth(width: number): number {
  if (!finite(width)) return SESSIONS_WIDTH.initial;
  return Math.min(SESSIONS_WIDTH.max, Math.max(SESSIONS_WIDTH.min, Math.round(width)));
}

/** The most the results panel may take: 60% of the window, never below its minimum. */
export function maxResultsWidth(viewport: number): number {
  return Math.max(RESULTS_WIDTH.min, Math.floor(viewport * RESULTS_WIDTH.maxFraction));
}

export function clampResultsWidth(width: number, viewport: number): number {
  if (!finite(width)) return RESULTS_WIDTH.initial;
  return Math.min(maxResultsWidth(viewport), Math.max(RESULTS_WIDTH.min, Math.round(width)));
}

/**
 * The width after a key on a resize handle: 16 px an arrow, 48 with Shift, Home and End to the
 * ends. `ArrowRight` always means "wider" here; the results panel, whose handle is on its left
 * edge, flips the sign itself. Null for any other key.
 */
export function stepWidth(
  current: number,
  key: string,
  shift: boolean,
  min: number,
  max: number
): number | null {
  const step = shift ? 48 : 16;
  let next: number;
  if (key === 'ArrowRight') next = current + step;
  else if (key === 'ArrowLeft') next = current - step;
  else if (key === 'Home') next = min;
  else if (key === 'End') next = max;
  else return null;
  return Math.min(max, Math.max(min, next));
}

export interface StoredLayout {
  sessionsWidth: number;
  resultsWidth: number;
  /** The sessions panel is a rail (wide windows; narrower ones always show the rail). */
  rail: boolean;
  /** Sessions whose results panel the person closed; the panel stays shut for them. */
  closedResults: string[];
  /** Folders the person folded in this browser (not stored on the server). */
  closedFolders: string[];
}

export const DEFAULT_LAYOUT: StoredLayout = {
  sessionsWidth: SESSIONS_WIDTH.initial,
  resultsWidth: RESULTS_WIDTH.initial,
  rail: false,
  closedResults: [],
  closedFolders: [],
};

/** shortcut: a plain cap; the oldest closed sessions are forgotten first. */
export const MAX_CLOSED = 100;

/** JSON of both ids, so an id that contains a separator cannot make two people share a key. */
export function layoutStorageKey(userId: string | undefined, tenantId: string | undefined): string {
  return `agents-layout:${JSON.stringify([userId ?? null, tenantId ?? null])}`;
}

function closedIds(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const ids = [...new Set(value.filter((x): x is string => typeof x === 'string' && x !== ''))];
  return ids.slice(-MAX_CLOSED);
}

export function loadLayout(key: string, viewport: number): StoredLayout {
  let parsed: unknown;
  try {
    const raw = localStorage.getItem(key);
    parsed = raw === null ? null : JSON.parse(raw);
  } catch {
    return { ...DEFAULT_LAYOUT };
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return { ...DEFAULT_LAYOUT };
  }
  const o = parsed as Record<string, unknown>;
  return {
    sessionsWidth: finite(o.sessionsWidth)
      ? clampSessionsWidth(o.sessionsWidth)
      : SESSIONS_WIDTH.initial,
    resultsWidth: finite(o.resultsWidth)
      ? clampResultsWidth(o.resultsWidth, viewport)
      : RESULTS_WIDTH.initial,
    rail: o.rail === true,
    closedResults: closedIds(o.closedResults),
    closedFolders: closedIds(o.closedFolders),
  };
}

/** A refused write (private mode, a full quota) is not an error: the layout just is not kept. */
export function saveLayout(key: string, layout: StoredLayout): void {
  try {
    localStorage.setItem(
      key,
      JSON.stringify({
        ...layout,
        closedResults: closedIds(layout.closedResults),
        closedFolders: closedIds(layout.closedFolders),
      })
    );
  } catch {
    // Not kept; the page keeps working with what it holds.
  }
}
