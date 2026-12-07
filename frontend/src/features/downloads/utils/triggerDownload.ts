/**
 * Start a browser download from a presigned URL.
 *
 * A hidden anchor click, not `window.open`: an anchor click is never treated as a
 * popup (window.open after an `await` is, and blockers drop it), and the URL's own
 * `Content-Disposition: attachment` makes the browser save instead of navigate. The
 * `download` attribute is set for same-origin URLs only — cross-origin it is ignored,
 * which is exactly why the server signs the filename into the URL.
 *
 * Several files are started a beat apart: most browsers coalesce, or block, a burst of
 * programmatic downloads started in the same task.
 */

import { logger } from '@/utils/logger';
import type { DownloadUrl } from '../types';

const STAGGER_MS = 400;

function isSafeUrl(url: string): boolean {
  try {
    const parsed = new URL(url, window.location.href);
    return (
      parsed.protocol === 'https:' ||
      parsed.protocol === 'blob:' ||
      parsed.origin === window.location.origin
    );
  } catch {
    return false;
  }
}

export function triggerDownload(file: Pick<DownloadUrl, 'url' | 'filename'>): boolean {
  if (!isSafeUrl(file.url)) {
    logger.warn('[downloads] refusing to open a non-https download URL');
    return false;
  }
  const anchor = document.createElement('a');
  anchor.href = file.url;
  anchor.rel = 'noopener';
  anchor.style.display = 'none';
  if (new URL(file.url, window.location.href).origin === window.location.origin) {
    anchor.download = file.filename;
  }
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  return true;
}

export function triggerDownloads(files: Array<Pick<DownloadUrl, 'url' | 'filename'>>): void {
  files.forEach((file, index) => {
    if (index === 0) {
      triggerDownload(file);
    } else {
      window.setTimeout(() => triggerDownload(file), index * STAGGER_MS);
    }
  });
}
