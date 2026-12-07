/**
 * chunkReload — recover from stale lazy-chunk references after a deploy.
 *
 * ## The failure
 *
 * The app is code-split, so routes and heavy viewers (e.g. the OpenSeadragon
 * image viewer) load as content-hashed chunks on demand. A deploy publishes new
 * hashes and the S3 sync runs with `--delete`, so the previous build's chunks
 * stop existing immediately. `index.html` is served `no-cache`, so a *fresh*
 * load is always consistent — but a session that was already open still holds
 * the OLD module graph in memory. The moment it lazy-loads a route it hasn't
 * visited yet, it requests a chunk that is gone and the import rejects with:
 *
 *   `Failed to fetch dynamically imported module: .../OsdImageViewer-<hash>.js`
 *
 * The user sees a blank panel or an error boundary on a page that works fine
 * after a manual refresh — which makes it look like a broken feature rather
 * than a stale client.
 *
 * ## The recovery
 *
 * A stale chunk reference is unrecoverable in-place: the correct new hash is
 * only known to the new `index.html`. So the fix is to reload the document
 * once, which re-fetches `index.html` (uncached) and with it the current module
 * graph. Because a reload that does NOT fix the problem would otherwise loop
 * forever, we record the attempt in `sessionStorage` and reload at most once
 * per tab, route pathname, and emitted build module. A second failure is left
 * to surface normally so a real bug stays visible instead of hiding behind a
 * refresh cycle.
 *
 * Vite emits `vite:preloadError` for failed module preloads, which covers the
 * common case. We also listen for the unhandled rejection, because a lazy
 * import triggered outside the preload path (React.lazy resolving during
 * render) surfaces there instead.
 */

import { logger } from './logger';

/** Marks that this tab already attempted a reload for a route and build. */
const RELOAD_FLAG_PREFIX = 'mlake-chunk-reload:';

/** Marks global listener installation across duplicate module evaluation. */
const INSTALL_FLAG = '__mediaLakeChunkReloadHandlerInstalled';

/** Message fragments browsers use for a failed dynamic import. */
const CHUNK_ERROR_PATTERNS = [
  'failed to fetch dynamically imported module',
  'error loading dynamically imported module',
  'failed to load module script',
  'importing a module script failed',
] as const;

interface ChunkReloadWindow extends Window {
  [INSTALL_FLAG]?: boolean;
}

function getBuildFingerprint(): string {
  try {
    return new URL(import.meta.url).pathname;
  } catch {
    return import.meta.url.split(/[?#]/, 1)[0];
  }
}

const BUILD_FINGERPRINT = getBuildFingerprint();

/** True when the error looks like a stale/missing lazy chunk. */
export function isChunkLoadError(reason: unknown): boolean {
  const message =
    reason instanceof Error
      ? `${reason.name}: ${reason.message}`
      : typeof reason === 'string'
        ? reason
        : '';
  if (!message) return false;
  const haystack = message.toLowerCase();
  return CHUNK_ERROR_PATTERNS.some((pattern) => haystack.includes(pattern));
}

function reloadKey(): string {
  // Key on pathname (not the full href) so a query-string difference cannot
  // grant a second reload for the same view.
  return `${RELOAD_FLAG_PREFIX}${encodeURIComponent(BUILD_FINGERPRINT)}:${window.location.pathname}`;
}

function alreadyTried(): boolean {
  try {
    return sessionStorage.getItem(reloadKey()) !== null;
  } catch {
    // Storage unavailable (private mode / blocked): reloading without a guard
    // risks a loop, so treat it as "already tried" and let the error surface.
    return true;
  }
}

function markTried(): boolean {
  try {
    const value = String(Date.now());
    sessionStorage.setItem(reloadKey(), value);
    return sessionStorage.getItem(reloadKey()) === value;
  } catch {
    return false;
  }
}

/** Reload once to pick up the current module graph. Returns true if reloading. */
function reloadOnce(source: string, reason: unknown): boolean {
  if (alreadyTried()) {
    logger.error(
      '[chunkReload] stale-chunk reload already attempted for this route and build; surfacing the error',
      { source, error: reason instanceof Error ? reason.message : String(reason) }
    );
    return false;
  }

  if (!markTried()) {
    logger.error('[chunkReload] could not persist reload guard; surfacing the error', {
      source,
      error: reason instanceof Error ? reason.message : String(reason),
    });
    return false;
  }

  logger.warn('[chunkReload] stale lazy chunk detected — reloading to pick up the new build', {
    source,
    error: reason instanceof Error ? reason.message : String(reason),
  });
  // Replace rather than reload() so the failed state is not kept in history.
  window.location.replace(window.location.href);
  return true;
}

/**
 * Install global listeners that recover from stale lazy-chunk references.
 * Idempotent across duplicate module evaluation and bootstrap calls.
 */
export function installChunkReloadHandler(): void {
  if (typeof window === 'undefined') return;

  const reloadWindow = window as ChunkReloadWindow;
  if (reloadWindow[INSTALL_FLAG]) return;
  reloadWindow[INSTALL_FLAG] = true;

  // Vite's own signal for a failed module preload.
  window.addEventListener('vite:preloadError', (event) => {
    const reason = (event as Event & { payload?: unknown }).payload;
    // Preventing the default stops Vite from rethrowing, since we handle it.
    if (reloadOnce('vite:preloadError', reason)) {
      event.preventDefault();
    }
  });

  // React.lazy / bare dynamic import rejections land here.
  window.addEventListener('unhandledrejection', (event) => {
    if (!isChunkLoadError(event.reason)) return;
    if (reloadOnce('unhandledrejection', event.reason)) {
      event.preventDefault();
    }
  });
}
