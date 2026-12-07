/**
 * Preconnect to the host that serves a TAMS store's segments.
 *
 * A TAMS player reads its segments straight from the store's presigned URLs, on a host
 * the page has not talked to yet, so the first segment pays DNS, TCP and TLS on the
 * critical path. The host is only known once the segment list has answered, too late to
 * help that load. So the first load in a browser profile records the host's ORIGIN (no
 * path, no query: the presigned parts never leave the request) per connector, and every
 * later visit to an asset of that connector preconnects to it while the page is still
 * resolving. The first visit in a profile gets no benefit.
 */

import { getApiBaseUrl } from '@/shared/api';
import { logger } from '@/utils/logger';
import { isApiUrl } from './apiAuthentication';

const STORAGE_PREFIX = 'ml.tams.segmentOrigin.';

function storageKey(connectorId: string): string {
  return `${STORAGE_PREFIX}${connectorId}`;
}

/** An https origin exactly as `URL.origin` spells it, or `null`. */
function httpsOrigin(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' ? url.origin : null;
  } catch {
    return null;
  }
}

/** The segment origin recorded for this connector, if any. */
export function storedSegmentOrigin(connectorId: string | null | undefined): string | null {
  if (!connectorId) return null;
  try {
    const stored = window.localStorage.getItem(storageKey(connectorId));
    // Only an exact origin is trusted back; anything else is ignored.
    const origin = httpsOrigin(stored);
    return origin !== null && origin === stored ? origin : null;
  } catch {
    return null;
  }
}

/**
 * Add `<link rel="preconnect" crossorigin>` for the connector's recorded segment origin,
 * once per document. `crossorigin` (anonymous) matches the player's uncredentialed CORS
 * segment requests, so the warmed connection is the one they use.
 */
export function preconnectSegmentOrigin(connectorId: string | null | undefined): void {
  const origin = storedSegmentOrigin(connectorId);
  if (!origin || typeof document === 'undefined') return;
  const existing = document.head.querySelectorAll<HTMLLinkElement>('link[rel="preconnect"]');
  for (const link of existing) {
    if (link.href.replace(/\/$/, '') === origin) return;
  }
  const link = document.createElement('link');
  link.rel = 'preconnect';
  link.href = origin;
  link.crossOrigin = 'anonymous';
  document.head.appendChild(link);
}

/** Whether a resource entry is a segment read: a cross-origin XHR that is not the API. */
function segmentOriginOf(entry: PerformanceResourceTiming, apiBaseUrl: string): string | null {
  if (entry.initiatorType !== 'xmlhttprequest') return null;
  const origin = httpsOrigin(entry.name);
  if (!origin || origin === window.location.origin) return null;
  if (isApiUrl(entry.name, apiBaseUrl)) return null;
  return origin;
}

/**
 * Watch this player's resource timings and record the first segment read's origin for the
 * connector. Returns the stop function (call it on unmount). Entries from before the call
 * are ignored, so another player's media on an earlier page cannot be recorded.
 */
export function watchSegmentOrigin(connectorId: string | null | undefined): () => void {
  if (!connectorId || typeof PerformanceObserver === 'undefined') return () => {};
  const since = performance.now();
  const apiBaseUrl = getApiBaseUrl() ?? '/v1';
  let observer: PerformanceObserver | null = null;
  try {
    observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries() as PerformanceResourceTiming[]) {
        if (entry.startTime < since) continue;
        const origin = segmentOriginOf(entry, apiBaseUrl);
        if (!origin) continue;
        try {
          window.localStorage.setItem(storageKey(connectorId), origin);
        } catch (error) {
          logger.debug('[segmentPreconnect] could not record the segment origin', { error });
        }
        observer?.disconnect();
        observer = null;
        return;
      }
    });
    observer.observe({ type: 'resource', buffered: true });
  } catch (error) {
    logger.debug('[segmentPreconnect] resource timing is unavailable', { error });
    observer = null;
  }
  return () => {
    observer?.disconnect();
    observer = null;
  };
}
