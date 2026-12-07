/**
 * The prompt dock's pure rules: where it shows, and how it names the page it asks about.
 *
 * Kept free of React so the rules are unit-tested directly, and so the dock and the app
 * shell (which pads the page while the dock shows) apply the same decision.
 */

/**
 * Routes where the dock never shows.
 *
 * - `/chat/$sessionId`: the full-page conversation has its own composer.
 * - `/editor`, `/assets/$id/edit`: the video editor fills the screen to the bottom; a box
 *   over its timeline would cover the tracks.
 * - `/review/$reviewId`: the review workspace is a full-height tool with its own controls at
 *   the bottom. The review LIST (`/review`) is an ordinary page and keeps the dock.
 */
const HIDDEN_ROUTES: readonly RegExp[] = [
  /^\/chat(\/|$)/,
  /^\/editor(\/|$)/,
  /^\/assets\/[^/]+\/edit(\/|$)/,
  /^\/review\/[^/]+/,
];

export function isDockHiddenRoute(pathname: string): boolean {
  return HIDDEN_ROUTES.some((route) => route.test(pathname));
}

export interface DockVisibilityInput {
  pathname: string;
  /** The user's preference (`appearance.showAgentDock`); absent means on. */
  preference: boolean | undefined;
  /** The chat panel is open: it has its own composer. */
  chatOpen: boolean;
  /** The environment has an assistant at all. */
  assistantConfigured: boolean;
}

export function isDockVisible({
  pathname,
  preference,
  chatOpen,
  assistantConfigured,
}: DockVisibilityInput): boolean {
  return preference !== false && !chatOpen && assistantConfigured && !isDockHiddenRoute(pathname);
}

/** What the dock says it is asking about, from the run's `activePageContext`. */
export type PageContextLabel =
  | { kind: 'asset' | 'pipeline' | 'collection'; name: string | null }
  | { kind: 'search'; query: string };

/**
 * The chip for a page context, or `null` when there is nothing worth naming.
 *
 * Only pages with a subject get a chip. The dashboard, settings and uploads still send their
 * page type with the run, but "Asking about: Home" tells the user nothing.
 *
 * `nameOf` looks a record's display name up (the query cache); `null` when it is not loaded,
 * and the chip falls back to "this asset" rather than showing an id.
 */
export function pageContextLabel(
  context: Record<string, unknown> | null,
  nameOf: (kind: 'asset' | 'pipeline' | 'collection', id: string) => string | null
): PageContextLabel | null {
  if (!context) return null;
  const id = (key: string) => (typeof context[key] === 'string' ? (context[key] as string) : '');
  switch (context.type) {
    case 'asset_detail': {
      const assetId = id('assetId');
      return assetId ? { kind: 'asset', name: nameOf('asset', assetId) } : null;
    }
    case 'canvas': {
      const pipelineId = id('pipelineId');
      return pipelineId ? { kind: 'pipeline', name: nameOf('pipeline', pipelineId) } : null;
    }
    case 'collection': {
      const collectionId = id('collectionId');
      return collectionId ? { kind: 'collection', name: nameOf('collection', collectionId) } : null;
    }
    case 'search': {
      const query = id('query').trim();
      return query ? { kind: 'search', query } : null;
    }
    default:
      return null;
  }
}

/**
 * A display name from a cached detail record, whatever envelope the feature caches.
 *
 * Asset detail caches the transformed `Asset` (`name`); resource-hook features cache the API
 * record, sometimes inside `data`. Reads the common name fields and nothing else.
 */
export function cachedDisplayName(record: unknown): string | null {
  const pick = (value: unknown): string | null => {
    if (!value || typeof value !== 'object') return null;
    const r = value as Record<string, unknown>;
    for (const key of ['name', 'title', 'displayName']) {
      const v = r[key];
      if (typeof v === 'string' && v.trim()) return v.trim();
    }
    return null;
  };
  return pick(record) ?? pick((record as { data?: unknown } | null)?.data);
}
