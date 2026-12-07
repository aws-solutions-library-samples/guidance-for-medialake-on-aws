import { PreviewError } from '../../diagnostics';

interface QueuedOperation {
  run: (sourceBuffer: SourceBuffer) => void;
  resolve: () => void;
  reject: (error: Error) => void;
}

interface AbortBarrier {
  promise: Promise<void>;
  resolve: () => void;
  reject: (error: Error) => void;
  onUpdateEnd: () => void;
  onError: () => void;
}

/**
 * SourceBufferCoordinator: the only subsystem allowed to mutate SourceBuffer
 * state. All operations are serialized through an internal queue and never
 * run while `updating` is true.
 */
export class SourceBufferCoordinator {
  private mediaSource: MediaSource;
  private sourceBuffer?: SourceBuffer;
  private queue: QueuedOperation[] = [];
  private active?: QueuedOperation;
  private activeUpdateEnd?: () => void;
  private activeError?: () => void;
  private abortBarrier?: AbortBarrier;
  private objectUrl?: string;
  private failed = false;
  private disposed = false;
  private errorReported = false;
  private openReject?: (error: PreviewError) => void;
  private sourceOpenListener?: () => void;
  private openAbortListener?: () => void;
  private openSignal?: AbortSignal;

  private constructor(
    private readonly video: HTMLVideoElement,
    private readonly mimeType: string,
    private readonly onError: (error: PreviewError) => void
  ) {
    this.mediaSource = new MediaSource();
    this.mediaSource.addEventListener('sourceclose', this.onSourceClose);
  }

  static async create(
    video: HTMLVideoElement,
    mimeType: string,
    onError: (error: PreviewError) => void,
    signal?: AbortSignal
  ): Promise<SourceBufferCoordinator> {
    if (typeof MediaSource === 'undefined' || !MediaSource.isTypeSupported(mimeType)) {
      throw new PreviewError('MSE_BUILD_FAILED', `MIME type not supported for MSE: ${mimeType}`);
    }
    const coordinator = new SourceBufferCoordinator(video, mimeType, onError);
    try {
      await coordinator.open(signal);
      return coordinator;
    } catch (error) {
      coordinator.dispose();
      throw error;
    }
  }

  private open(signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      const rejectOpen = (error: PreviewError) => {
        this.cleanupOpenListeners();
        reject(error);
      };
      this.openReject = rejectOpen;
      this.sourceOpenListener = () => {
        if (this.disposed || signal?.aborted) {
          rejectOpen(new PreviewError('MSE_BUILD_FAILED', 'MediaSource creation cancelled'));
          return;
        }
        try {
          this.sourceBuffer = this.mediaSource.addSourceBuffer(this.mimeType);
          this.cleanupOpenListeners();
          resolve();
        } catch (error) {
          rejectOpen(
            new PreviewError(
              'MSE_BUILD_FAILED',
              `addSourceBuffer failed: ${(error as Error).message}`
            )
          );
        }
      };
      this.mediaSource.addEventListener('sourceopen', this.sourceOpenListener, { once: true });

      if (signal) {
        this.openSignal = signal;
        this.openAbortListener = () =>
          rejectOpen(new PreviewError('MSE_BUILD_FAILED', 'MediaSource creation cancelled'));
        if (signal.aborted) {
          this.openAbortListener();
          return;
        }
        signal.addEventListener('abort', this.openAbortListener, { once: true });
      }

      this.objectUrl = URL.createObjectURL(this.mediaSource);
      this.video.src = this.objectUrl;
    });
  }

  /** Serialize an operation; runs only when the buffer is not updating. */
  private enqueue(run: (sourceBuffer: SourceBuffer) => void): Promise<void> {
    if (this.disposed || this.failed) {
      return Promise.reject(new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer unavailable'));
    }
    return new Promise((resolve, reject) => {
      this.queue.push({ run, resolve, reject });
      this.drain();
    });
  }

  private drain(): void {
    const sourceBuffer = this.sourceBuffer;
    if (
      this.disposed ||
      this.failed ||
      this.abortBarrier ||
      !sourceBuffer ||
      sourceBuffer.updating ||
      this.active
    )
      return;
    const operation = this.queue.shift();
    if (!operation) return;
    this.active = operation;
    try {
      operation.run(sourceBuffer);
      if (sourceBuffer.updating) {
        this.activeUpdateEnd = () => this.finishActive(operation);
        this.activeError = () =>
          this.failActive(
            operation,
            new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer operation failed')
          );
        sourceBuffer.addEventListener('updateend', this.activeUpdateEnd, { once: true });
        sourceBuffer.addEventListener('error', this.activeError, { once: true });
      } else {
        this.finishActive(operation);
      }
    } catch (error) {
      this.rejectActive(
        new PreviewError(
          'SOURCE_BUFFER_ERROR',
          `SourceBuffer op threw: ${(error as Error).message}`
        ),
        operation
      );
      this.drain();
    }
  }

  private finishActive(expected: QueuedOperation): void {
    const operation = this.active;
    if (!operation || operation !== expected) return;
    this.cleanupActiveListeners();
    this.active = undefined;
    operation.resolve();
    this.drain();
  }

  private rejectActive(error: Error, expected?: QueuedOperation): void {
    const operation = this.active;
    if (!operation || (expected && operation !== expected)) return;
    this.cleanupActiveListeners();
    this.active = undefined;
    operation.reject(error);
  }

  private rejectAll(error: Error): void {
    this.rejectActive(error);
    const queued = this.queue.splice(0);
    for (const operation of queued) operation.reject(error);
  }

  private cleanupActiveListeners(): void {
    if (this.sourceBuffer && this.activeUpdateEnd) {
      this.sourceBuffer.removeEventListener('updateend', this.activeUpdateEnd);
    }
    if (this.sourceBuffer && this.activeError) {
      this.sourceBuffer.removeEventListener('error', this.activeError);
    }
    this.activeUpdateEnd = undefined;
    this.activeError = undefined;
  }

  private cleanupOpenListeners(): void {
    if (this.sourceOpenListener) {
      this.mediaSource.removeEventListener('sourceopen', this.sourceOpenListener);
    }
    if (this.openSignal && this.openAbortListener) {
      this.openSignal.removeEventListener('abort', this.openAbortListener);
    }
    this.sourceOpenListener = undefined;
    this.openSignal = undefined;
    this.openAbortListener = undefined;
    this.openReject = undefined;
  }

  private settleAbortBarrier(error?: Error): void {
    const barrier = this.abortBarrier;
    if (!barrier) return;
    this.sourceBuffer?.removeEventListener('updateend', barrier.onUpdateEnd);
    this.sourceBuffer?.removeEventListener('error', barrier.onError);
    this.abortBarrier = undefined;
    if (error) barrier.reject(error);
    else {
      barrier.resolve();
      this.drain();
    }
  }

  private failActive(operation: QueuedOperation, error: PreviewError): void {
    if (this.active !== operation) return;
    this.fail(error);
  }

  private fail(error: PreviewError): void {
    if (this.disposed || this.failed) return;
    this.failed = true;
    this.rejectAll(error);
    if (!this.errorReported) {
      this.errorReported = true;
      this.onError(error);
    }
  }

  private onSourceClose = (): void => {
    if (this.disposed) return;
    if (!this.sourceBuffer) {
      this.openReject?.(
        new PreviewError('MSE_BUILD_FAILED', 'MediaSource closed before SourceBuffer creation')
      );
      return;
    }
    const error = new PreviewError('SOURCE_BUFFER_ERROR', 'MediaSource closed');
    this.settleAbortBarrier(error);
    this.fail(error);
  };

  /** Configure placement, then append one media buffer. */
  appendWithWindow(
    data: ArrayBuffer,
    opts: { timestampOffsetSec: number; appendWindowStartSec: number; appendWindowEndSec: number }
  ): Promise<void> {
    return this.enqueue((sourceBuffer) => {
      sourceBuffer.timestampOffset = opts.timestampOffsetSec;
      sourceBuffer.appendWindowStart = Math.max(0, opts.appendWindowStartSec);
      sourceBuffer.appendWindowEnd = opts.appendWindowEndSec;
      sourceBuffer.appendBuffer(data);
    });
  }

  /** Append an init segment (no window filtering). */
  appendInit(data: ArrayBuffer, timestampOffsetSec: number): Promise<void> {
    return this.enqueue((sourceBuffer) => {
      sourceBuffer.appendWindowStart = 0;
      sourceBuffer.appendWindowEnd = Number.POSITIVE_INFINITY;
      sourceBuffer.timestampOffset = timestampOffsetSec;
      sourceBuffer.appendBuffer(data);
    });
  }

  remove(startSec: number, endSec: number): Promise<void> {
    return this.enqueue((sourceBuffer) => {
      if (endSec > startSec) sourceBuffer.remove(startSec, endSec);
    });
  }

  /** Cancel mutations, then wait until SourceBuffer emits abort's terminal updateend. */
  abort(): Promise<void> {
    if (this.disposed) return Promise.resolve();
    if (this.failed) {
      return Promise.reject(new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer unavailable'));
    }
    if (this.abortBarrier) return this.abortBarrier.promise;

    const cancellation = new DOMException('SourceBuffer operation cancelled', 'AbortError');
    this.rejectAll(cancellation);
    const sourceBuffer = this.sourceBuffer;
    if (!sourceBuffer?.updating) return Promise.resolve();

    let resolveBarrier!: () => void;
    let rejectBarrier!: (error: Error) => void;
    const promise = new Promise<void>((resolve, reject) => {
      resolveBarrier = resolve;
      rejectBarrier = reject;
    });
    const onUpdateEnd = () => this.settleAbortBarrier();
    const onError = () => {
      const error = new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer abort failed');
      this.settleAbortBarrier(error);
      this.fail(error);
    };
    this.abortBarrier = {
      promise,
      resolve: resolveBarrier,
      reject: rejectBarrier,
      onUpdateEnd,
      onError,
    };
    sourceBuffer.addEventListener('updateend', onUpdateEnd, { once: true });
    sourceBuffer.addEventListener('error', onError, { once: true });
    try {
      sourceBuffer.abort();
    } catch (cause) {
      const error = new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer abort threw', cause);
      this.settleAbortBarrier(error);
      this.fail(error);
    }
    return promise;
  }

  setDuration(durationSec: number): Promise<void> {
    return this.enqueue(() => {
      this.mediaSource.duration = durationSec;
    });
  }

  endOfStream(): Promise<void> {
    return this.enqueue(() => {
      if (this.mediaSource.readyState === 'open') this.mediaSource.endOfStream();
    });
  }

  getBufferedRanges(): Array<{ startMs: number; endMs: number }> {
    const ranges: Array<{ startMs: number; endMs: number }> = [];
    const buffered = this.sourceBuffer?.buffered;
    if (!buffered) return ranges;
    for (let index = 0; index < buffered.length; index += 1) {
      ranges.push({ startMs: buffered.start(index) * 1000, endMs: buffered.end(index) * 1000 });
    }
    return ranges;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.failed = true;
    const disposalError = new PreviewError('SOURCE_BUFFER_ERROR', 'SourceBuffer disposed');
    this.openReject?.(new PreviewError('MSE_BUILD_FAILED', 'MediaSource creation cancelled'));
    this.cleanupOpenListeners();
    this.settleAbortBarrier(disposalError);
    this.rejectAll(disposalError);
    this.cleanupActiveListeners();
    this.mediaSource.removeEventListener('sourceclose', this.onSourceClose);
    if (this.sourceBuffer) {
      try {
        if (this.sourceBuffer.updating) this.sourceBuffer.abort();
        if (this.mediaSource.readyState === 'open') {
          this.mediaSource.removeSourceBuffer(this.sourceBuffer);
        }
      } catch {
        // Best-effort teardown.
      }
    }
    if (this.objectUrl) {
      URL.revokeObjectURL(this.objectUrl);
      this.objectUrl = undefined;
    }
    this.sourceBuffer = undefined;
  }
}
