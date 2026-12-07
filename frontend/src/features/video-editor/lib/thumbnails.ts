import type { Clip } from './model';
import type { AssetUrlProvider } from './url-provider';

/**
 * Thumbnails are approximate editorial aids, not exact frame guarantees.
 * Generation is lazy and failures must never block editing.
 *
 * Canvas capture requires CORS on remote media (`crossOrigin='anonymous'`) —
 * degrade silently without it.
 */

export interface ThumbnailRequest {
  assetId: string;
  /** Source media time to capture (approximate). */
  sourceTimeMs: number;
  width: number;
  height: number;
}

export interface Thumbnail {
  assetId: string;
  sourceTimeMs: number;
  /** Data URL (jpeg). */
  dataUrl: string;
}

/** Plan evenly spaced thumbnail capture times for a clip's source range. */
export function planClipThumbnails(clip: Clip, tileWidthPx: number, clipWidthPx: number): number[] {
  const count = Math.max(1, Math.floor(clipWidthPx / tileWidthPx));
  const span = clip.sourceOutMs - clip.sourceInMs;
  const times: number[] = [];
  for (let i = 0; i < count; i++) {
    times.push(clip.sourceInMs + (span * (i + 0.5)) / count);
  }
  return times;
}

export class ThumbnailGenerator {
  private cache = new Map<string, Thumbnail>();
  private queue: Array<{ request: ThumbnailRequest; resolve: (t: Thumbnail | undefined) => void }> =
    [];
  private working = false;

  constructor(private readonly urlProvider: AssetUrlProvider) {}

  private cacheKey(request: ThumbnailRequest): string {
    return `${request.assetId}@${Math.round(request.sourceTimeMs / 500) * 500}`;
  }

  getCached(request: ThumbnailRequest): Thumbnail | undefined {
    return this.cache.get(this.cacheKey(request));
  }

  /** Resolve to undefined on failure — missing thumbnails never block editing. */
  request(request: ThumbnailRequest): Promise<Thumbnail | undefined> {
    const cached = this.getCached(request);
    if (cached) return Promise.resolve(cached);
    return new Promise((resolve) => {
      this.queue.push({ request, resolve });
      void this.drain();
    });
  }

  private async drain(): Promise<void> {
    if (this.working) return;
    this.working = true;
    while (this.queue.length > 0) {
      const item = this.queue.shift()!;
      try {
        const thumb = await this.capture(item.request);
        this.cache.set(this.cacheKey(item.request), thumb);
        item.resolve(thumb);
      } catch {
        item.resolve(undefined);
      }
    }
    this.working = false;
  }

  private async capture(request: ThumbnailRequest): Promise<Thumbnail> {
    const url = await this.urlProvider.get(request.assetId);
    return new Promise((resolve, reject) => {
      const video = document.createElement('video');
      video.muted = true;
      video.preload = 'auto';
      video.crossOrigin = 'anonymous';
      const cleanup = () => {
        video.removeAttribute('src');
        video.load();
      };
      const timer = setTimeout(() => {
        cleanup();
        reject(new Error('Thumbnail capture timed out'));
      }, 10_000);
      const capture = () => {
        try {
          const canvas = document.createElement('canvas');
          canvas.width = request.width;
          canvas.height = request.height;
          const ctx = canvas.getContext('2d');
          if (!ctx) throw new Error('No 2d context');
          ctx.drawImage(video, 0, 0, request.width, request.height);
          const dataUrl = canvas.toDataURL('image/jpeg', 0.7);
          clearTimeout(timer);
          cleanup();
          resolve({ assetId: request.assetId, sourceTimeMs: request.sourceTimeMs, dataUrl });
        } catch (e) {
          clearTimeout(timer);
          cleanup();
          reject(e);
        }
      };
      video.addEventListener('seeked', capture, { once: true });
      video.addEventListener(
        'error',
        () => {
          clearTimeout(timer);
          cleanup();
          reject(new Error('Thumbnail media error'));
        },
        { once: true }
      );
      video.addEventListener(
        'loadedmetadata',
        () => {
          video.currentTime = request.sourceTimeMs / 1000;
        },
        { once: true }
      );
      video.src = url;
    });
  }
}
