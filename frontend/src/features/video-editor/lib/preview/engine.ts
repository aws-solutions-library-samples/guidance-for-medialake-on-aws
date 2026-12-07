import type { DiagnosticsBus } from '../diagnostics';
import type { EditorDocument } from '../model';
import type { AssetUrlProvider } from '../url-provider';

/**
 * Stable playback contract exposed by every preview engine. The preview layer
 * is a playback orchestration service, not a player widget: the UI talks to
 * the controller, never to a video element.
 */
export interface PreviewEngine {
  load(doc: EditorDocument): Promise<void>;
  play(): Promise<void>;
  pause(): void;
  seek(timeMs: number): Promise<void>;
  setPlaybackRate(rate: number): void;
  rebuild(range?: { fromMs: number; toMs?: number }): Promise<void>;
  getCurrentTimeMs(): number;
  getDurationMs(): number;
  dispose(): void;
}

export interface RuntimeCapabilities {
  mse: boolean;
  htmlVideo: boolean;
}

export function detectRuntimeCapabilities(): RuntimeCapabilities {
  return {
    mse: typeof MediaSource !== 'undefined' && typeof MediaSource.isTypeSupported === 'function',
    htmlVideo: typeof document !== 'undefined' && !!document.createElement('video').canPlayType,
  };
}

/** Context handed to engine factories by the controller. */
export interface PreviewEngineContext {
  /** Host element the engine mounts its media element(s) into. */
  host: HTMLElement;
  urlProvider: AssetUrlProvider;
  diagnostics: DiagnosticsBus;
  /** Engines push time updates so the UI stays in sync without polling. */
  onTimeUpdate: (timeMs: number) => void;
  onEnded: () => void;
  /** Fatal engine failure; controller decides on fallback. */
  onFatalError: (error: unknown) => void;
}

export type PreviewEngineFactory = (context: PreviewEngineContext) => PreviewEngine;
