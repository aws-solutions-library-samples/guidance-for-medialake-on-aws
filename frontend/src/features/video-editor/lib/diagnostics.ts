/**
 * Video-editor diagnostics: structured events and errors for the preview
 * system.
 *
 * Diagnostics are first-class here because the browser preview is
 * intentionally approximate and fallback decisions must be explicit.
 */

export type PreviewStrategy = 'mse-sequence' | 'direct-clip';

export type ErrorCode =
  | 'ASSET_PROBE_FAILED'
  | 'ASSET_URL_EXPIRED'
  | 'ASSET_UNSUPPORTED'
  | 'ASSET_INCOMPATIBLE_FOR_SEQUENCE_PREVIEW'
  | 'MSE_BUILD_FAILED'
  | 'SOURCE_BUFFER_ERROR'
  | 'PREVIEW_FALLBACK_TRIGGERED'
  | 'DIRECT_PREVIEW_FAILED';

export type DiagnosticEvent =
  | { type: 'preview-strategy-selected'; strategy: PreviewStrategy }
  | { type: 'asset-probed'; assetId: string; previewClass: string }
  | { type: 'preview-rebuild'; fromMs: number; cause?: string }
  | { type: 'buffered-ranges'; ranges: Array<{ startMs: number; endMs: number }> }
  | { type: 'session-state'; state: string }
  | { type: 'url-refreshed'; assetId: string }
  | { type: 'warning'; code: string; message: string }
  | { type: 'error'; code: ErrorCode; message: string };

export interface TimestampedDiagnosticEvent {
  event: DiagnosticEvent;
  atMs: number;
}

export type DiagnosticListener = (event: DiagnosticEvent) => void;

export class PreviewError extends Error {
  constructor(
    readonly code: ErrorCode,
    message: string,
    readonly errorCause?: unknown
  ) {
    super(message);
    this.name = 'PreviewError';
  }
}

/**
 * Typed pub/sub bus with a bounded ring buffer of recent events so a
 * diagnostics surface can show history without subscribing from t=0.
 */
export class DiagnosticsBus {
  private listeners = new Set<DiagnosticListener>();
  private buffer: TimestampedDiagnosticEvent[] = [];

  constructor(private readonly bufferSize = 500) {}

  emit(event: DiagnosticEvent): void {
    this.buffer.push({ event, atMs: Date.now() });
    if (this.buffer.length > this.bufferSize) this.buffer.shift();
    for (const listener of this.listeners) {
      try {
        listener(event);
      } catch {
        // Diagnostics listeners must never break the pipeline.
      }
    }
  }

  warning(code: string, message: string): void {
    this.emit({ type: 'warning', code, message });
  }

  error(code: ErrorCode, message: string): void {
    this.emit({ type: 'error', code, message });
  }

  subscribe(listener: DiagnosticListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  getRecent(): readonly TimestampedDiagnosticEvent[] {
    return this.buffer;
  }

  clear(): void {
    this.buffer = [];
  }
}
