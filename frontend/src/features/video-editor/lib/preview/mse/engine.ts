import { PreviewError } from '../../diagnostics';
import type { EditorDocument } from '../../model';
import type { PreviewEngine, PreviewEngineContext, PreviewEngineFactory } from '../engine';
import { SourceBufferCoordinator } from './coordinator';
import { resolveSeekTarget, sniffMimeCodecs, splitFmp4 } from './fmp4';
import { buildPlaybackSegments, segmentsFrom, type PlaybackSegment } from './planner';

function cancellationError(): DOMException {
  return new DOMException('MSE preview operation cancelled', 'AbortError');
}

function isCancellation(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError';
}

interface AssetBytes {
  init: Uint8Array;
  media: Uint8Array;
}

/**
 * MSE sequence engine: assembles the editorial sequence into one logical
 * playback stream using append windows and timestamp offsets. This is a
 * continuity engine for editorial preview, not a frame-accurate decoder.
 *
 * Note: this implementation fetches whole assets and relies on append-window
 * filtering for trims. A production build would use sidx-indexed range
 * fetches; the module boundaries here keep that a local change.
 */
export class MsePreviewEngine implements PreviewEngine {
  private video: HTMLVideoElement;
  private coordinator?: SourceBufferCoordinator;
  private doc?: EditorDocument;
  private segments: PlaybackSegment[] = [];
  private assetCache = new Map<string, AssetBytes>();
  private built = false;
  private rafId?: number;
  private disposed = false;
  private generation = 0;
  private transportToken = 0;
  private wantsPlayback = false;
  private operationController?: AbortController;
  private operationPromise?: Promise<void>;
  private pendingTransportCancellations = new Set<() => void>();

  constructor(private readonly context: PreviewEngineContext) {
    this.video = document.createElement('video');
    this.video.playsInline = true;
    this.video.style.width = '100%';
    this.video.style.height = '100%';
    this.video.style.objectFit = 'contain';
    this.video.style.background = 'black';
    context.host.appendChild(this.video);
    this.video.addEventListener('waiting', this.onWaiting);
    this.video.addEventListener('ended', this.onEnded);
  }

  async load(doc: EditorDocument): Promise<void> {
    if (this.disposed) return;
    this.doc = doc;
    if (!this.built) {
      const operation = this.beginAsyncWork();
      const work = this.build(operation.generation, operation.signal);
      this.operationPromise = work;
      try {
        await work;
        this.assertCurrent(operation.generation);
        this.built = true;
      } finally {
        if (this.operationPromise === work) this.operationPromise = undefined;
      }
    }
  }

  async rebuild(range?: { fromMs: number; toMs?: number }): Promise<void> {
    if (!this.doc || !this.coordinator || this.disposed) return;
    const resumePlayback = this.wantsPlayback;
    const transportToken = this.beginTransport();
    this.wantsPlayback = resumePlayback;
    this.video.pause();
    this.stopLoop();
    const operation = this.beginAsyncWork();
    const coordinator = this.coordinator;
    const work = (async () => {
      await coordinator.abort();
      this.assertCurrent(operation.generation);
      const fromMs = range?.fromMs ?? 0;
      const segments = await raceWithAbort(
        buildPlaybackSegments(this.doc!, this.context.urlProvider),
        operation.signal
      );
      this.assertCurrent(operation.generation);
      await coordinator.remove(fromMs / 1000, Number.POSITIVE_INFINITY);
      this.assertCurrent(operation.generation);
      await this.appendSegments(
        coordinator,
        segmentsFrom(segments, fromMs),
        operation.generation,
        operation.signal
      );
      this.assertCurrent(operation.generation);
      await raceWithAbort(coordinator.setDuration(this.doc!.durationMs / 1000), operation.signal);
      this.assertCurrent(operation.generation);
      this.segments = segments;
      this.emitBufferedRanges();
    })();
    this.operationPromise = work;
    try {
      await work;
      if (resumePlayback && this.isCurrentTransport(transportToken) && this.wantsPlayback) {
        await this.playVideo(transportToken);
        this.startLoop();
      }
    } catch (error) {
      if (this.isCurrentTransport(transportToken) && !isCancellation(error)) {
        this.wantsPlayback = false;
        this.video.pause();
        this.stopLoop();
      }
      throw error;
    } finally {
      if (this.operationPromise === work) this.operationPromise = undefined;
    }
  }

  async play(): Promise<void> {
    if (this.disposed) return;
    const token = this.beginTransport();
    this.wantsPlayback = true;
    await this.takeTransportOwnership();
    if (!this.isCurrentTransport(token)) throw cancellationError();
    if (this.video.currentTime * 1000 >= this.getDurationMs() - 1) {
      const target = resolveSeekTarget(this.segments, 0, this.getDurationMs());
      this.video.currentTime = target / 1000;
      this.context.onTimeUpdate(target);
    }
    try {
      await this.playVideo(token);
    } catch (error) {
      if (!this.isCurrentTransport(token)) throw cancellationError();
      this.wantsPlayback = false;
      this.video.pause();
      this.stopLoop();
      throw error;
    }
    this.startLoop();
  }

  pause(): void {
    if (this.disposed) return;
    this.beginTransport();
    this.wantsPlayback = false;
    this.video.pause();
    this.stopLoop();
  }

  async seek(timeMs: number): Promise<void> {
    if (this.disposed) return;
    const token = this.beginTransport();
    this.wantsPlayback = false;
    this.video.pause();
    this.stopLoop();
    await this.takeTransportOwnership();
    if (!this.isCurrentTransport(token)) throw cancellationError();
    const target = resolveSeekTarget(this.segments, timeMs, this.getDurationMs());
    this.video.currentTime = target / 1000;
    if (this.isCurrentTransport(token)) this.context.onTimeUpdate(target);
  }

  setPlaybackRate(rate: number): void {
    if (!this.disposed) this.video.playbackRate = rate;
  }

  getCurrentTimeMs(): number {
    return this.video.currentTime * 1000;
  }

  getDurationMs(): number {
    return this.doc?.durationMs ?? 0;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.generation += 1;
    this.invalidateTransportWaits();
    this.wantsPlayback = false;
    this.operationController?.abort();
    this.operationController = undefined;
    this.stopLoop();
    this.video.removeEventListener('waiting', this.onWaiting);
    this.video.removeEventListener('ended', this.onEnded);
    this.video.pause();
    this.coordinator?.dispose();
    this.coordinator = undefined;
    this.video.removeAttribute('src');
    this.video.load();
    this.video.remove();
  }

  private beginAsyncWork(): { generation: number; signal: AbortSignal } {
    this.operationController?.abort();
    this.operationController = new AbortController();
    this.generation += 1;
    return { generation: this.generation, signal: this.operationController.signal };
  }

  private isCurrent(generation: number): boolean {
    return !this.disposed && generation === this.generation;
  }

  private isCurrentTransport(token: number): boolean {
    return !this.disposed && token === this.transportToken;
  }

  private beginTransport(): number {
    this.invalidateTransportWaits();
    return this.transportToken;
  }

  private invalidateTransportWaits(): void {
    this.transportToken += 1;
    const cancellations = [...this.pendingTransportCancellations];
    this.pendingTransportCancellations.clear();
    for (const cancel of cancellations) cancel();
  }

  private raceWithTransport<T>(promise: Promise<T>, token: number): Promise<T> {
    if (!this.isCurrentTransport(token)) return Promise.reject(cancellationError());
    return new Promise<T>((resolve, reject) => {
      let settled = false;
      const cleanup = () => this.pendingTransportCancellations.delete(cancel);
      const finish = (callback: () => void) => {
        if (settled) return;
        settled = true;
        cleanup();
        callback();
      };
      const cancel = () => finish(() => reject(cancellationError()));
      this.pendingTransportCancellations.add(cancel);
      promise.then(
        (value) => finish(() => resolve(value)),
        (error: unknown) => finish(() => reject(error))
      );
    });
  }

  private async playVideo(token: number): Promise<void> {
    const playPromise = this.video.play();
    void playPromise.then(
      () => {
        if (!this.isCurrentTransport(token) && !this.wantsPlayback) this.video.pause();
      },
      () => undefined
    );
    await this.raceWithTransport(playPromise, token);
    if (!this.isCurrentTransport(token)) throw cancellationError();
  }

  private assertCurrent(generation: number): void {
    if (!this.isCurrent(generation)) throw cancellationError();
  }

  private async takeTransportOwnership(): Promise<void> {
    const operation = this.operationPromise;
    const operationSignal = this.operationController?.signal;
    if (!operation) return;
    try {
      await operation;
    } catch (error) {
      if (!isCancellation(error) || !operationSignal?.aborted) throw error;
    }
  }

  private async build(generation: number, signal: AbortSignal): Promise<void> {
    const doc = this.doc;
    if (!doc) throw new PreviewError('MSE_BUILD_FAILED', 'No document');
    const segments = await raceWithAbort(
      buildPlaybackSegments(doc, this.context.urlProvider),
      signal
    );
    this.assertCurrent(generation);
    if (segments.length === 0)
      throw new PreviewError('MSE_BUILD_FAILED', 'No video segments to assemble');

    const first = await this.getAssetBytes(segments[0]!, generation, signal);
    this.assertCurrent(generation);
    const mimeCandidates = sniffMimeCodecs(first.init);
    let mimeType: string | undefined;
    for (const candidate of mimeCandidates) {
      if (MediaSource.isTypeSupported(candidate)) {
        mimeType = candidate;
        break;
      }
    }
    if (!mimeType)
      throw new PreviewError(
        'MSE_BUILD_FAILED',
        `No supported MIME candidate (tried: ${mimeCandidates.join(' | ')})`
      );

    let coordinator: SourceBufferCoordinator | undefined;
    try {
      coordinator = await SourceBufferCoordinator.create(
        this.video,
        mimeType,
        (error) => {
          if (!this.disposed && this.coordinator === coordinator) {
            this.context.onFatalError(error);
          }
        },
        signal
      );
      this.assertCurrent(generation);
      await this.appendSegments(coordinator, segments, generation, signal);
      this.assertCurrent(generation);
      await raceWithAbort(coordinator.setDuration(doc.durationMs / 1000), signal);
      this.assertCurrent(generation);
      const previousCoordinator = this.coordinator;
      this.coordinator = coordinator;
      this.segments = segments;
      previousCoordinator?.dispose();
      this.emitBufferedRanges();
    } catch (error) {
      if (coordinator && this.coordinator !== coordinator) coordinator.dispose();
      throw error;
    }
  }

  private async appendSegments(
    coordinator: SourceBufferCoordinator,
    segments: PlaybackSegment[],
    generation: number,
    signal: AbortSignal
  ): Promise<void> {
    for (const segment of segments) {
      this.assertCurrent(generation);
      const bytes = await this.getAssetBytes(segment, generation, signal);
      this.assertCurrent(generation);
      const timestampOffsetSec = (segment.timelineStartMs - segment.sourceInMs) / 1000;
      await raceWithAbort(
        coordinator.appendInit(toArrayBuffer(bytes.init), timestampOffsetSec),
        signal
      );
      this.assertCurrent(generation);
      await raceWithAbort(
        coordinator.appendWithWindow(toArrayBuffer(bytes.media), {
          timestampOffsetSec,
          appendWindowStartSec: segment.timelineStartMs / 1000,
          appendWindowEndSec: segment.timelineEndMs / 1000,
        }),
        signal
      );
      this.assertCurrent(generation);
    }
  }

  private async getAssetBytes(
    segment: PlaybackSegment,
    generation: number,
    signal: AbortSignal
  ): Promise<AssetBytes> {
    const cached = this.assetCache.get(segment.assetId);
    if (cached) return cached;
    let response = await raceWithAbort(fetch(segment.assetUrl, { signal }), signal);
    this.assertCurrent(generation);
    if (!response.ok) {
      const url = await raceWithAbort(this.context.urlProvider.refresh(segment.assetId), signal);
      this.assertCurrent(generation);
      this.context.diagnostics.emit({ type: 'url-refreshed', assetId: segment.assetId });
      response = await raceWithAbort(fetch(url, { signal }), signal);
      this.assertCurrent(generation);
      if (!response.ok)
        throw new PreviewError(
          'ASSET_URL_EXPIRED',
          `Fetch failed for asset ${segment.assetId} (${response.status})`
        );
    }
    const body = await raceWithAbort(response.arrayBuffer(), signal);
    const bytes = new Uint8Array(body);
    this.assertCurrent(generation);
    let split: { init: Uint8Array; media: Uint8Array };
    try {
      split = splitFmp4(bytes);
    } catch (error) {
      throw new PreviewError(
        'ASSET_INCOMPATIBLE_FOR_SEQUENCE_PREVIEW',
        `${segment.assetId}: ${(error as Error).message}`
      );
    }
    this.assertCurrent(generation);
    this.assetCache.set(segment.assetId, split);
    return split;
  }

  private emitBufferedRanges(): void {
    if (!this.coordinator || this.disposed) return;
    this.context.diagnostics.emit({
      type: 'buffered-ranges',
      ranges: this.coordinator.getBufferedRanges(),
    });
  }

  private startLoop(): void {
    this.stopLoop();
    const tick = () => {
      if (this.disposed || this.video.paused) return;
      this.context.onTimeUpdate(this.video.currentTime * 1000);
      this.rafId = requestAnimationFrame(tick);
    };
    this.rafId = requestAnimationFrame(tick);
  }

  private stopLoop(): void {
    if (this.rafId !== undefined) cancelAnimationFrame(this.rafId);
    this.rafId = undefined;
  }

  /** Stalls inside unbuffered gaps skip ahead to the next segment. */
  private onWaiting = (): void => {
    if (this.disposed) return;
    const timeMs = this.video.currentTime * 1000;
    const inSegment = this.segments.some(
      (segment) => timeMs >= segment.timelineStartMs && timeMs < segment.timelineEndMs - 30
    );
    if (!inSegment) {
      const target = resolveSeekTarget(this.segments, timeMs, this.getDurationMs());
      if (target > timeMs) this.video.currentTime = target / 1000;
    }
  };

  private onEnded = (): void => {
    if (this.disposed) return;
    this.beginTransport();
    this.wantsPlayback = false;
    this.stopLoop();
    this.context.onEnded();
  };
}

function raceWithAbort<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  if (signal.aborted) return Promise.reject(new DOMException('Aborted', 'AbortError'));
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener('abort', onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener('abort', onAbort);
        reject(error);
      }
    );
  });
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
}

export const createMsePreviewEngine: PreviewEngineFactory = (context) =>
  new MsePreviewEngine(context);
