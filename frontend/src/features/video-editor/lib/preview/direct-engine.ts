import { PreviewError } from '../diagnostics';
import { getActiveVideoClipAt } from '../selectors';
import { mapTimelineToSource, type Clip, type EditorDocument, clipAssetId } from '../model';
import type { PreviewEngine, PreviewEngineContext, PreviewEngineFactory } from './engine';

function cancellationError(): DOMException {
  return new DOMException('Preview operation cancelled', 'AbortError');
}

function isCancellation(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError';
}

/**
 * Direct playback engine: the stable fallback path, treated as first-class.
 * For MediaLake proxies (progressive MP4) this is the primary path.
 *
 * Maps editorial time to the active clip, switches media sources at clip
 * boundaries, seeks inside the active source, and preserves one consistent
 * global playhead. Gaps in the sequence advance the playhead over black.
 */
export class DirectPreviewEngine implements PreviewEngine {
  private video: HTMLVideoElement;
  private doc?: EditorDocument;
  private timelineMs = 0;
  private userRate = 1;
  private playing = false;
  private wantsPlayback = false;
  private rafId?: number;
  private activeClip?: Clip;
  private currentAssetUrl?: string;
  private readyAssetUrl?: string;
  private gapClockStart?: { wallMs: number; timelineMs: number };
  private disposed = false;
  private generation = 0;
  private advanceInFlight = false;
  private pendingWaitCancellations = new Set<() => void>();
  private refreshedOnce = new Set<string>();
  private refreshedUrls = new Map<string, string>();
  private refreshInFlight?: { assetId: string; generation: number; promise: Promise<string> };
  private pendingSourceGeneration?: number;

  constructor(private readonly context: PreviewEngineContext) {
    this.video = document.createElement('video');
    this.video.playsInline = true;
    this.video.style.width = '100%';
    this.video.style.height = '100%';
    this.video.style.objectFit = 'contain';
    this.video.style.background = 'black';
    this.video.preload = 'auto';
    this.video.addEventListener('error', this.onVideoError);
    context.host.appendChild(this.video);
  }

  async load(doc: EditorDocument): Promise<void> {
    if (this.disposed) return;
    this.doc = doc;
    if (this.timelineMs > doc.durationMs) this.timelineMs = doc.durationMs;
  }

  async rebuild(): Promise<void> {
    if (!this.doc || this.disposed) return;
    const resumePlayback = this.wantsPlayback;
    const generation = this.beginOperation();
    try {
      await this.applyPosition(this.timelineMs, generation);
      this.assertCurrent(generation);
      if (resumePlayback) {
        if (this.activeClip) await this.safePlay(generation);
        else this.startGapClock(generation);
        this.assertCurrent(generation);
        this.playing = true;
        this.startLoop();
      }
    } catch (error) {
      this.stopCurrentPlayback(generation, error);
      throw error;
    }
  }

  async play(): Promise<void> {
    if (!this.doc) throw new PreviewError('DIRECT_PREVIEW_FAILED', 'No document loaded');
    if (this.disposed) return;
    this.wantsPlayback = true;
    const generation = this.beginOperation();
    try {
      if (this.timelineMs >= this.doc.durationMs) this.timelineMs = 0;
      await this.applyPosition(this.timelineMs, generation);
      this.assertCurrent(generation);
      if (this.activeClip) {
        await this.safePlay(generation);
      } else {
        this.startGapClock(generation);
      }
      this.assertCurrent(generation);
      this.playing = true;
      this.startLoop();
    } catch (error) {
      this.stopCurrentPlayback(generation, error);
      throw error;
    }
  }

  pause(): void {
    if (this.disposed) return;
    this.wantsPlayback = false;
    this.beginOperation();
    this.playing = false;
    this.stopLoop();
    this.video.pause();
    this.gapClockStart = undefined;
  }

  async seek(timeMs: number): Promise<void> {
    if (!this.doc || this.disposed) return;
    const resumePlayback = this.wantsPlayback;
    const generation = this.beginOperation();
    this.video.pause();
    this.timelineMs = Math.max(0, Math.min(timeMs, this.doc.durationMs));
    this.gapClockStart = undefined;
    try {
      await this.applyPosition(this.timelineMs, generation);
      this.assertCurrent(generation);
      if (resumePlayback) {
        if (this.activeClip) await this.safePlay(generation);
        else this.startGapClock(generation);
        this.assertCurrent(generation);
        this.playing = true;
        this.startLoop();
      }
    } catch (error) {
      this.stopCurrentPlayback(generation, error);
      throw error;
    }
  }

  setPlaybackRate(rate: number): void {
    if (this.disposed) return;
    this.userRate = rate;
    this.applyVideoRate();
    if (this.gapClockStart) this.startGapClock(this.generation);
  }

  getCurrentTimeMs(): number {
    return this.timelineMs;
  }

  getDurationMs(): number {
    return this.doc?.durationMs ?? 0;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.wantsPlayback = false;
    this.invalidatePendingWaits();
    this.playing = false;
    this.stopLoop();
    this.video.removeEventListener('error', this.onVideoError);
    this.video.pause();
    this.video.removeAttribute('src');
    this.video.load();
    this.video.remove();
  }

  private beginOperation(): number {
    this.invalidatePendingWaits();
    this.playing = false;
    this.stopLoop();
    return this.generation;
  }

  private invalidatePendingWaits(): void {
    this.generation += 1;
    const cancellations = [...this.pendingWaitCancellations];
    this.pendingWaitCancellations.clear();
    for (const cancel of cancellations) cancel();
  }

  private isCurrent(generation: number): boolean {
    return !this.disposed && generation === this.generation;
  }

  private assertCurrent(generation: number): void {
    if (!this.isCurrent(generation)) throw cancellationError();
  }

  private stopCurrentPlayback(generation: number, error: unknown): void {
    if (!this.isCurrent(generation) || isCancellation(error)) return;
    this.wantsPlayback = false;
    this.playing = false;
    this.gapClockStart = undefined;
    this.stopLoop();
    this.video.pause();
  }

  private raceWithOperation<T>(promise: Promise<T>, generation: number): Promise<T> {
    if (!this.isCurrent(generation)) return Promise.reject(cancellationError());
    return new Promise<T>((resolve, reject) => {
      let settled = false;
      const cleanup = () => this.pendingWaitCancellations.delete(cancel);
      const finish = (callback: () => void) => {
        if (settled) return;
        settled = true;
        cleanup();
        callback();
      };
      const cancel = () => finish(() => reject(cancellationError()));
      this.pendingWaitCancellations.add(cancel);
      promise.then(
        (value) => finish(() => resolve(value)),
        (error: unknown) => finish(() => reject(error))
      );
    });
  }

  private applyVideoRate(): void {
    this.video.playbackRate = this.userRate;
  }

  /** Position the media element (or gap state) for a timeline instant. */
  private async applyPosition(timelineMs: number, generation: number): Promise<void> {
    this.assertCurrent(generation);
    if (!this.doc) return;
    const clip = getActiveVideoClipAt(this.doc, timelineMs);
    this.activeClip = clip;

    if (!clip) {
      this.video.pause();
      this.video.style.visibility = 'hidden';
      return;
    }

    this.video.style.visibility = 'visible';
    const asset = this.doc.assets[clipAssetId(clip)];
    if (!asset)
      throw new PreviewError('DIRECT_PREVIEW_FAILED', `Missing asset ${clipAssetId(clip)}`);

    const url =
      this.refreshedUrls.get(asset.id) ??
      (await this.raceWithOperation(this.context.urlProvider.get(asset.id), generation));
    this.assertCurrent(generation);
    if (url !== this.currentAssetUrl || url !== this.readyAssetUrl) {
      this.currentAssetUrl = url;
      this.readyAssetUrl = undefined;
      const readyUrl = await this.setSourceAndWait(url, generation, asset.id);
      this.assertCurrent(generation);
      this.currentAssetUrl = readyUrl;
      this.readyAssetUrl = readyUrl;
    }

    await this.applyClipPosition(clip, timelineMs, generation);
  }

  private async applyClipPosition(
    clip: Clip,
    timelineMs: number,
    generation: number
  ): Promise<void> {
    const sourceMs = mapTimelineToSource(clip, timelineMs);
    const targetSec = sourceMs / 1000;
    if (Math.abs(this.video.currentTime - targetSec) > 0.05) {
      await this.seekVideo(targetSec, generation);
      this.assertCurrent(generation);
    }
    this.applyVideoRate();
    const mutedByTrack = this.doc?.tracks[clip.trackId]?.muted ?? false;
    this.video.muted = !!clip.muted || mutedByTrack;
    this.video.volume = clip.volume ?? 1;
  }

  private async setSourceAndWait(
    url: string,
    generation: number,
    assetId?: string
  ): Promise<string> {
    this.pendingSourceGeneration = generation;
    try {
      await this.waitForVideoEvent(
        'loadedmetadata',
        'Failed to load media source',
        generation,
        () => {
          this.video.src = url;
        }
      );
      return url;
    } catch (error) {
      if (!assetId || isCancellation(error)) throw error;
      return this.refreshAssetUrl(assetId, generation);
    } finally {
      if (this.pendingSourceGeneration === generation) this.pendingSourceGeneration = undefined;
    }
  }

  private refreshAssetUrl(assetId: string, generation: number): Promise<string> {
    const existing = this.refreshInFlight;
    if (existing?.assetId === assetId && existing.generation === generation) {
      return existing.promise;
    }
    if (this.refreshedOnce.has(assetId)) {
      return Promise.reject(
        new PreviewError('DIRECT_PREVIEW_FAILED', `Media error on asset ${assetId}`)
      );
    }

    const promise = (async () => {
      const url = await this.raceWithOperation(
        this.context.urlProvider.refresh(assetId),
        generation
      );
      this.assertCurrent(generation);
      this.refreshedOnce.add(assetId);
      this.context.diagnostics.emit({ type: 'url-refreshed', assetId });
      this.refreshedUrls.set(assetId, url);
      this.currentAssetUrl = url;
      this.readyAssetUrl = undefined;
      const readyUrl = await this.setSourceAndWait(url, generation);
      this.assertCurrent(generation);
      this.currentAssetUrl = readyUrl;
      this.readyAssetUrl = readyUrl;
      return readyUrl;
    })();
    this.refreshInFlight = { assetId, generation, promise };
    const clear = () => {
      if (this.refreshInFlight?.promise === promise) this.refreshInFlight = undefined;
    };
    void promise.then(clear, clear);
    return promise;
  }

  private seekVideo(targetSec: number, generation: number): Promise<void> {
    return this.waitForVideoEvent('seeked', 'Failed to seek media source', generation, () => {
      try {
        this.video.currentTime = targetSec;
      } catch {
        return true;
      }
      return Math.abs(this.video.currentTime - targetSec) < 0.001;
    });
  }

  private waitForVideoEvent(
    eventName: 'loadedmetadata' | 'seeked',
    errorMessage: string,
    generation: number,
    start: () => boolean | void
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        this.video.removeEventListener(eventName, onReady);
        this.video.removeEventListener('error', onError);
        this.pendingWaitCancellations.delete(onCancel);
      };
      const finish = (error?: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        if (error) reject(error);
        else resolve();
      };
      const onReady = () => finish();
      const onError = () => finish(new PreviewError('DIRECT_PREVIEW_FAILED', errorMessage));
      const onCancel = () => finish(cancellationError());

      if (!this.isCurrent(generation)) {
        onCancel();
        return;
      }
      this.pendingWaitCancellations.add(onCancel);
      this.video.addEventListener(eventName, onReady, { once: true });
      this.video.addEventListener('error', onError, { once: true });
      try {
        if (start() === true) finish();
      } catch (error) {
        finish(error instanceof Error ? error : new Error(String(error)));
      }
    });
  }

  private async safePlay(generation: number): Promise<void> {
    const playPromise = this.video.play();
    void playPromise.then(
      () => {
        if (!this.isCurrent(generation) && !this.wantsPlayback) this.video.pause();
      },
      () => undefined
    );
    try {
      await this.raceWithOperation(playPromise, generation);
      this.assertCurrent(generation);
    } catch (error) {
      if (!this.isCurrent(generation)) throw cancellationError();
      if ((error as Error).name === 'NotAllowedError') throw error;
      throw new PreviewError(
        'DIRECT_PREVIEW_FAILED',
        `play() failed: ${(error as Error).message}`,
        error
      );
    }
  }

  private startGapClock(generation: number): void {
    if (!this.isCurrent(generation)) return;
    this.gapClockStart = { wallMs: performance.now(), timelineMs: this.timelineMs };
  }

  private startLoop(): void {
    this.stopLoop();
    this.scheduleNextFrame();
  }

  private scheduleNextFrame(): void {
    if (!this.playing || this.disposed || this.rafId !== undefined) return;
    this.rafId = requestAnimationFrame(() => {
      this.rafId = undefined;
      if (!this.playing || this.disposed || this.advanceInFlight) return;
      const generation = this.generation;
      this.advanceInFlight = true;
      void this.advance(generation)
        .catch((error) => {
          if (this.isCurrent(generation) && !isCancellation(error)) {
            this.stopCurrentPlayback(generation, error);
            this.context.onFatalError(error);
          }
        })
        .finally(() => {
          this.advanceInFlight = false;
          this.scheduleNextFrame();
        });
    });
  }

  private stopLoop(): void {
    if (this.rafId !== undefined) cancelAnimationFrame(this.rafId);
    this.rafId = undefined;
  }

  /** Per-frame clock update: derive timeline time, handle boundaries. */
  private async advance(generation: number): Promise<void> {
    this.assertCurrent(generation);
    if (!this.doc) return;
    const doc = this.doc;

    if (this.activeClip) {
      const clip = this.activeClip;
      const sourceMs = this.video.currentTime * 1000;
      const timeMs = clip.startMs + (sourceMs - clip.sourceInMs);
      this.timelineMs = Math.max(this.timelineMs, Math.min(timeMs, clip.endMs));
      if (timeMs >= clip.endMs - 1) {
        await this.crossBoundary(clip.endMs, generation);
        return;
      }
    } else if (this.gapClockStart) {
      const elapsed = (performance.now() - this.gapClockStart.wallMs) * this.userRate;
      this.timelineMs = this.gapClockStart.timelineMs + elapsed;
      const nextClipStart = this.nextClipStartAfter(this.gapClockStart.timelineMs);
      const boundary = nextClipStart ?? doc.durationMs;
      if (this.timelineMs >= boundary) {
        await this.crossBoundary(boundary, generation);
        return;
      }
    }

    this.assertCurrent(generation);
    if (this.timelineMs >= doc.durationMs) {
      this.timelineMs = doc.durationMs;
      this.pause();
      if (!this.disposed) this.context.onEnded();
      return;
    }
    this.context.onTimeUpdate(this.timelineMs);
  }

  private async crossBoundary(boundaryMs: number, generation: number): Promise<void> {
    this.assertCurrent(generation);
    if (!this.doc) return;
    this.timelineMs = boundaryMs;
    this.gapClockStart = undefined;
    if (boundaryMs >= this.doc.durationMs) {
      this.timelineMs = this.doc.durationMs;
      this.wantsPlayback = false;
      this.playing = false;
      this.stopLoop();
      this.video.pause();
      this.context.onTimeUpdate(this.timelineMs);
      this.context.onEnded();
      return;
    }
    await this.applyPosition(boundaryMs, generation);
    this.assertCurrent(generation);
    if (this.playing) {
      if (this.activeClip) await this.safePlay(generation);
      else this.startGapClock(generation);
    }
    this.assertCurrent(generation);
    this.context.onTimeUpdate(this.timelineMs);
  }

  private nextClipStartAfter(timeMs: number): number | undefined {
    if (!this.doc) return undefined;
    let next: number | undefined;
    for (const clip of Object.values(this.doc.clips)) {
      const asset = this.doc.assets[clipAssetId(clip)];
      if (asset?.kind !== 'video') continue;
      if (clip.startMs > timeMs && (next === undefined || clip.startMs < next)) next = clip.startMs;
    }
    return next;
  }

  private onVideoError = async (): Promise<void> => {
    if (this.disposed || !this.activeClip) return;
    const generation = this.generation;
    if (this.pendingSourceGeneration === generation) return;
    const clip = this.activeClip;
    const joiningRefresh =
      this.refreshInFlight?.assetId === clipAssetId(clip) &&
      this.refreshInFlight.generation === generation;
    try {
      await this.refreshAssetUrl(clipAssetId(clip), generation);
      if (joiningRefresh) return;
      this.assertCurrent(generation);
      await this.applyClipPosition(clip, this.timelineMs, generation);
      this.assertCurrent(generation);
      if (this.playing) await this.safePlay(generation);
    } catch (error) {
      if (joiningRefresh || !this.isCurrent(generation) || isCancellation(error)) return;
      this.stopCurrentPlayback(generation, error);
      this.context.diagnostics.error(
        'ASSET_URL_EXPIRED',
        `URL refresh failed for ${clipAssetId(clip)}`
      );
      this.context.onFatalError(
        new PreviewError(
          'DIRECT_PREVIEW_FAILED',
          `Media error on asset ${clipAssetId(clip)}`,
          error
        )
      );
    }
  };
}

export const createDirectPreviewEngine: PreviewEngineFactory = (context) =>
  new DirectPreviewEngine(context);
