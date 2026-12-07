import { DiagnosticsBus, PreviewError, type PreviewStrategy } from '../diagnostics';
import type { EditorDocument } from '../model';
import type { AssetUrlProvider } from '../url-provider';
import {
  detectRuntimeCapabilities,
  type PreviewEngine,
  type PreviewEngineFactory,
  type RuntimeCapabilities,
} from './engine';
import { selectPreviewStrategy } from './strategy';

function isCancellation(error: unknown): boolean {
  return (
    typeof error === 'object' && error !== null && 'name' in error && error.name === 'AbortError'
  );
}

export type PreviewStatus =
  | 'idle'
  | 'loading'
  | 'ready'
  | 'playing'
  | 'paused'
  | 'seeking'
  | 'error';

export interface PreviewControllerState {
  status: PreviewStatus;
  strategy?: PreviewStrategy;
  currentTimeMs: number;
  durationMs: number;
  playbackRate: number;
  lastError?: { code: string; message: string };
}

export type PreviewStateListener = (state: PreviewControllerState) => void;

export interface PreviewControllerOptions {
  urlProvider: AssetUrlProvider;
  diagnostics?: DiagnosticsBus;
  engines: Partial<Record<PreviewStrategy, PreviewEngineFactory>>;
  capabilities?: RuntimeCapabilities;
  /** Debounce for preview rebuilds during rapid edits/drags. */
  rebuildDebounceMs?: number;
}

/**
 * Preview orchestration service. Owns the session lifecycle, selects the
 * engine strategy, exposes the transport contract, and falls back from MSE
 * to direct playback on failure. The UI presents one playhead and one
 * timeline regardless of the active engine.
 */
export class PreviewController {
  readonly diagnostics: DiagnosticsBus;
  private readonly capabilities: RuntimeCapabilities;
  private readonly rebuildDebounceMs: number;

  private host?: HTMLElement;
  private engine?: PreviewEngine;
  private pendingEngine?: PreviewEngine;
  private readonly disposedEngines = new WeakSet<PreviewEngine>();
  private doc?: EditorDocument;
  private state: PreviewControllerState = {
    status: 'idle',
    currentTimeMs: 0,
    durationMs: 0,
    playbackRate: 1,
  };
  private listeners = new Set<PreviewStateListener>();
  private forceDirect = false;
  private loadToken = 0;
  private transportToken = 0;
  private rebuildToken = 0;
  private wantsPlayback = false;
  private disposed = false;

  private pendingRebuildFromMs?: number;
  private activeRebuildFromMs?: number;
  private activeRebuildToken?: number;
  private rebuildTimer?: ReturnType<typeof setTimeout>;

  constructor(private readonly options: PreviewControllerOptions) {
    this.diagnostics = options.diagnostics ?? new DiagnosticsBus();
    this.capabilities = options.capabilities ?? detectRuntimeCapabilities();
    this.rebuildDebounceMs = options.rebuildDebounceMs ?? 150;
  }

  getState(): PreviewControllerState {
    return this.state;
  }

  subscribe(listener: PreviewStateListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Mount point for engine media elements. Must be set before load(). */
  attach(host: HTMLElement): void {
    this.host = host;
  }

  async load(doc: EditorDocument): Promise<void> {
    if (this.disposed) return;
    this.doc = doc;
    await this.startSession(doc, this.state.currentTimeMs);
  }

  /**
   * React to a document change. Re-selects strategy when needed, otherwise
   * schedules a debounced incremental rebuild from the invalidation point.
   */
  notifyDocumentChange(doc: EditorDocument, invalidation?: { previewFromMs?: number }): void {
    if (this.disposed) return;
    this.doc = doc;
    if (!this.engine) {
      if (this.pendingEngine) void this.startSession(doc, this.state.currentTimeMs);
      return;
    }

    const decision = selectPreviewStrategy(doc, this.capabilities, this.forceDirect);
    if (decision.strategy !== this.state.strategy) {
      void this.startSession(doc, this.state.currentTimeMs);
      return;
    }

    const invalidationFromMs = invalidation?.previewFromMs ?? 0;
    const fromMs =
      this.activeRebuildFromMs === undefined
        ? invalidationFromMs
        : Math.min(invalidationFromMs, this.activeRebuildFromMs);
    this.pendingRebuildFromMs =
      this.pendingRebuildFromMs === undefined
        ? fromMs
        : Math.min(this.pendingRebuildFromMs, fromMs);
    const rebuildToken = ++this.rebuildToken;
    if (this.rebuildTimer) clearTimeout(this.rebuildTimer);
    this.rebuildTimer = setTimeout(
      () => void this.flushRebuild(rebuildToken),
      this.rebuildDebounceMs
    );
  }

  async play(): Promise<void> {
    const engine = this.engine;
    if (!engine || this.disposed) return;
    const token = ++this.transportToken;
    this.wantsPlayback = true;
    try {
      await engine.play();
      if (!this.isCurrentTransport(token, engine)) return;
      this.setState({ status: 'playing' });
    } catch (error) {
      if (this.isCurrentTransport(token, engine)) {
        this.wantsPlayback = false;
        if (!isCancellation(error)) this.handleEngineFailure(error, engine);
      }
    }
  }

  pause(): void {
    const engine = this.engine;
    if (!engine || this.disposed) return;
    this.transportToken += 1;
    this.wantsPlayback = false;
    engine.pause();
    if (this.engine === engine && !this.disposed) {
      this.setState({ status: 'paused', currentTimeMs: engine.getCurrentTimeMs() });
    }
  }

  async seek(timeMs: number): Promise<void> {
    const engine = this.engine;
    const doc = this.doc;
    if (!engine || !doc || this.disposed) return;
    const token = ++this.transportToken;
    const resumePlayback = this.wantsPlayback;
    const clamped = Math.max(0, Math.min(timeMs, doc.durationMs));
    this.setState({ status: 'seeking', currentTimeMs: clamped });
    try {
      await engine.seek(clamped);
      if (!this.isCurrentTransport(token, engine)) return;
      if (resumePlayback) {
        await engine.play();
        if (!this.isCurrentTransport(token, engine)) return;
      }
      this.setState({ status: resumePlayback ? 'playing' : 'ready', currentTimeMs: clamped });
    } catch (error) {
      if (this.isCurrentTransport(token, engine)) {
        if (isCancellation(error)) {
          this.wantsPlayback = false;
          this.setState({
            status: 'ready',
            currentTimeMs: engine.getCurrentTimeMs(),
          });
        } else {
          this.wantsPlayback = false;
          this.handleEngineFailure(error, engine);
        }
      }
    }
  }

  setPlaybackRate(rate: number): void {
    if (this.disposed) return;
    this.engine?.setPlaybackRate(rate);
    this.setState({ playbackRate: rate });
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.loadToken += 1;
    this.transportToken += 1;
    this.rebuildToken += 1;
    this.wantsPlayback = false;
    if (this.rebuildTimer) clearTimeout(this.rebuildTimer);
    this.rebuildTimer = undefined;
    this.pendingRebuildFromMs = undefined;
    this.activeRebuildFromMs = undefined;
    this.activeRebuildToken = undefined;
    const engine = this.engine;
    const pendingEngine = this.pendingEngine;
    this.engine = undefined;
    this.pendingEngine = undefined;
    this.disposeEngine(engine);
    this.disposeEngine(pendingEngine);
    this.setState({ status: 'idle' });
    this.listeners.clear();
  }

  private async startSession(doc: EditorDocument, resumeAtMs: number): Promise<void> {
    if (this.disposed) return;
    const token = ++this.loadToken;
    this.transportToken += 1;
    this.rebuildToken += 1;
    if (this.rebuildTimer) clearTimeout(this.rebuildTimer);
    this.rebuildTimer = undefined;
    this.pendingRebuildFromMs = undefined;
    this.activeRebuildFromMs = undefined;
    this.activeRebuildToken = undefined;

    if (!this.host) throw new Error('PreviewController.attach(host) must be called before load()');

    const decision = selectPreviewStrategy(doc, this.capabilities, this.forceDirect);
    const factory = this.options.engines[decision.strategy] ?? this.options.engines['direct-clip'];
    if (!factory) {
      this.setState({
        status: 'error',
        lastError: { code: 'DIRECT_PREVIEW_FAILED', message: 'No preview engine registered' },
      });
      return;
    }

    const previousEngine = this.engine;
    const previousPendingEngine = this.pendingEngine;
    this.engine = undefined;
    this.pendingEngine = undefined;
    this.disposeEngine(previousEngine);
    this.disposeEngine(previousPendingEngine);
    this.host.replaceChildren();
    this.setState({ status: 'loading', strategy: decision.strategy });
    this.diagnostics.emit({ type: 'preview-strategy-selected', strategy: decision.strategy });
    this.diagnostics.emit({ type: 'session-state', state: `loading (${decision.reason})` });

    let engine!: PreviewEngine;
    engine = factory({
      host: this.host,
      urlProvider: this.options.urlProvider,
      diagnostics: this.diagnostics,
      onTimeUpdate: (timeMs) => {
        if (!this.disposed && this.engine === engine) this.setState({ currentTimeMs: timeMs });
      },
      onEnded: () => {
        if (!this.disposed && this.engine === engine) {
          this.wantsPlayback = false;
          this.setState({ status: 'paused' });
        }
      },
      onFatalError: (error) => {
        if (!this.disposed && this.engine === engine) this.handleEngineFailure(error, engine);
      },
    });
    this.pendingEngine = engine;

    try {
      await engine.load(doc);
      if (!this.isCurrentLoad(token) || this.pendingEngine !== engine) {
        if (this.pendingEngine === engine) this.pendingEngine = undefined;
        this.disposeEngine(engine);
        return;
      }
      await engine.seek(Math.min(resumeAtMs, doc.durationMs));
      if (!this.isCurrentLoad(token) || this.pendingEngine !== engine) {
        if (this.pendingEngine === engine) this.pendingEngine = undefined;
        this.disposeEngine(engine);
        return;
      }
      this.pendingEngine = undefined;
      this.engine = engine;
      this.setState({
        status: 'ready',
        durationMs: engine.getDurationMs(),
        currentTimeMs: engine.getCurrentTimeMs(),
      });
      this.diagnostics.emit({ type: 'session-state', state: 'ready' });
    } catch (e) {
      if (this.engine === engine) this.engine = undefined;
      if (this.pendingEngine === engine) this.pendingEngine = undefined;
      this.disposeEngine(engine);
      if (!this.isCurrentLoad(token)) return;
      this.handleLoadFailure(decision.strategy, e);
    }
  }

  private async flushRebuild(token: number): Promise<void> {
    if (token !== this.rebuildToken || this.disposed) return;
    const fromMs = this.pendingRebuildFromMs;
    this.pendingRebuildFromMs = undefined;
    this.rebuildTimer = undefined;
    const engine = this.engine;
    const doc = this.doc;
    if (fromMs === undefined || !engine || !doc || this.disposed) return;
    this.activeRebuildFromMs = fromMs;
    this.activeRebuildToken = token;
    const supersededSeeking = this.state.status === 'seeking';
    const transportToken = ++this.transportToken;
    if (supersededSeeking) {
      this.setState({ status: 'ready', currentTimeMs: engine.getCurrentTimeMs() });
    }
    this.diagnostics.emit({ type: 'preview-rebuild', fromMs });
    try {
      await engine.load(doc);
      if (!this.isCurrentRebuild(token, engine)) return;
      await engine.rebuild({ fromMs });
      if (!this.isCurrentRebuild(token, engine)) return;
      this.setState({
        durationMs: engine.getDurationMs(),
        ...(supersededSeeking && transportToken === this.transportToken
          ? { status: this.wantsPlayback ? ('playing' as const) : ('ready' as const) }
          : {}),
      });
    } catch (error) {
      if (this.isCurrentRebuild(token, engine) && !isCancellation(error)) {
        this.wantsPlayback = false;
        this.handleEngineFailure(error, engine);
      }
    } finally {
      if (this.activeRebuildToken === token) {
        this.activeRebuildFromMs = undefined;
        this.activeRebuildToken = undefined;
      }
    }
  }

  private handleLoadFailure(strategy: PreviewStrategy, error: unknown): void {
    if (this.disposed || isCancellation(error)) return;
    const message = error instanceof Error ? error.message : String(error);
    if (strategy === 'mse-sequence') {
      this.diagnostics.error('MSE_BUILD_FAILED', message);
      this.diagnostics.error('PREVIEW_FALLBACK_TRIGGERED', 'Falling back to direct-clip preview');
      this.forceDirect = true;
      if (this.doc) void this.startSession(this.doc, this.state.currentTimeMs);
      return;
    }
    this.diagnostics.error('DIRECT_PREVIEW_FAILED', message);
    this.setState({ status: 'error', lastError: { code: 'DIRECT_PREVIEW_FAILED', message } });
  }

  private handleEngineFailure(error: unknown, engine: PreviewEngine): void {
    if (this.disposed || this.engine !== engine || isCancellation(error)) return;
    this.transportToken += 1;
    this.wantsPlayback = false;
    const message =
      error instanceof PreviewError
        ? error.message
        : error instanceof Error
          ? error.message
          : String(error);
    const strategy = this.state.strategy;
    if (strategy === 'mse-sequence') {
      this.diagnostics.error(
        'PREVIEW_FALLBACK_TRIGGERED',
        `MSE session failed (${message}); switching to direct preview`
      );
      this.forceDirect = true;
      if (this.doc) void this.startSession(this.doc, this.state.currentTimeMs);
      return;
    }
    this.diagnostics.error('DIRECT_PREVIEW_FAILED', message);
    this.setState({ status: 'error', lastError: { code: 'DIRECT_PREVIEW_FAILED', message } });
  }

  private disposeEngine(engine?: PreviewEngine): void {
    if (!engine || this.disposedEngines.has(engine)) return;
    this.disposedEngines.add(engine);
    engine.dispose();
  }

  private isCurrentLoad(token: number): boolean {
    return !this.disposed && token === this.loadToken;
  }

  private isCurrentTransport(token: number, engine: PreviewEngine): boolean {
    return !this.disposed && token === this.transportToken && this.engine === engine;
  }

  private isCurrentRebuild(token: number, engine: PreviewEngine): boolean {
    return !this.disposed && token === this.rebuildToken && this.engine === engine;
  }

  private setState(patch: Partial<PreviewControllerState>): void {
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener(this.state);
  }
}
