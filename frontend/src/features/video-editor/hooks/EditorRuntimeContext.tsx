/**
 * Editor runtime React bindings.
 *
 * The runtime object composes the headless services (store, probe, preview
 * controller with both engines). Components dispatch semantic commands and
 * read via useSyncExternalStore; they never mutate the document or talk to
 * media elements directly.
 */

import {
  createContext,
  useContext,
  useEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { resolvePlaybackUrl } from '@/features/asset-detail/api/playback';
import type { Asset } from '@/features/asset-detail/types';
import {
  EditorRuntime,
  ExpiringUrlProvider,
  generateId,
  type EditorState,
  type PreviewControllerState,
} from '../lib';

const RuntimeContext = createContext<EditorRuntime | null>(null);

export interface EditorRuntimeProviderProps {
  runtime: EditorRuntime;
  children: ReactNode;
}

export function EditorRuntimeProvider({ runtime, children }: EditorRuntimeProviderProps) {
  return <RuntimeContext.Provider value={runtime}>{children}</RuntimeContext.Provider>;
}

export function useEditorRuntime(): EditorRuntime {
  const runtime = useContext(RuntimeContext);
  if (!runtime) throw new Error('useEditorRuntime must be used inside <EditorRuntimeProvider>');
  return runtime;
}

/** Reactive editor state (document, playhead, selection). */
export function useEditorState(): EditorState {
  const runtime = useEditorRuntime();
  return useSyncExternalStore(
    (onChange) => runtime.store.subscribe(onChange),
    () => runtime.store.getState()
  );
}

/** Reactive preview state (status, strategy, time, duration). */
export function usePreviewState(): PreviewControllerState {
  const runtime = useEditorRuntime();
  return useSyncExternalStore(
    (onChange) => runtime.preview.subscribe(onChange),
    () => runtime.preview.getState()
  );
}

/**
 * Signed playback URLs carry a ~1h TTL; treat the cached copy as stale well
 * before that so a long editing session refreshes transparently.
 */
const URL_TTL_MS = 30 * 60 * 1000;

/**
 * Create a MediaLake-wired editor runtime for one video asset.
 *
 * - Resolves media through the SAME flow the asset-detail player uses
 *   (`POST assets/{id}/resolve` purpose=viewing_proxy → signed URL), via an
 *   ExpiringUrlProvider so mid-session expiry refreshes transparently.
 * - Registers + probes the asset, then pre-inserts it as a single full-length
 *   clip so the user immediately sees something editable.
 * - Effect-owned so React StrictMode's mount → dispose → remount cycle always
 *   ends with a live, fully wired runtime. Everything lives in memory only;
 *   no backend writes.
 */
export function useMediaLakeEditorRuntime(asset: Asset | undefined): EditorRuntime | null {
  const [runtime, setRuntime] = useState<EditorRuntime | null>(null);
  const assetId = asset?.assetId;
  const assetName = asset?.name;
  const isVideo = asset?.type === 'video';
  const knownDurationMs = isVideo
    ? Math.round(((asset.typeMetadata as { duration?: number } | undefined)?.duration ?? 0) * 1000)
    : 0;

  useEffect(() => {
    if (!assetId || !isVideo) return;
    let cancelled = false;

    const urlProvider = new ExpiringUrlProvider(async (id) => ({
      url: await resolvePlaybackUrl(id),
      expiresAtMs: Date.now() + URL_TTL_MS,
    }));
    const instance = new EditorRuntime({ urlProvider });

    const trackId = generateId('track');
    instance.store.dispatch({
      type: 'add-track',
      track: { id: trackId, kind: 'video', clipIds: [] },
    });

    void (async () => {
      await instance.addAsset({
        id: assetId,
        kind: 'video',
        displayName: assetName,
        knownDurationMs: knownDurationMs > 0 ? knownDurationMs : undefined,
      });
      if (cancelled) return;
      // Pre-insert the whole asset as one editable clip when its duration is
      // known (probe or asset metadata). Without a duration there is nothing
      // valid to insert — the user still gets a working, empty timeline.
      const durationMs = instance.store.getDocument().assets[assetId]?.durationMs ?? 0;
      if (durationMs > 0 && Object.keys(instance.store.getDocument().clips).length === 0) {
        instance.store.dispatch({
          type: 'insert-clip',
          clip: {
            id: generateId('clip'),
            source: { kind: 'asset', assetId },
            trackId,
            startMs: 0,
            endMs: durationMs,
            sourceInMs: 0,
            sourceOutMs: durationMs,
            playbackRate: 1,
          },
        });
      }
      if (!cancelled) setRuntime(instance);
    })();

    return () => {
      cancelled = true;
      instance.dispose();
      setRuntime(null);
    };
  }, [assetId, assetName, isVideo, knownDurationMs]);

  return runtime;
}

/**
 * Create a blank MediaLake-wired editor runtime for the standalone editor.
 *
 * - No initial asset: the document starts empty with a single empty video
 *   track, so the timeline shows a lane and dropped bin videos concatenate onto
 *   it (see {@link EditorRuntime.insertFromRef}).
 * - Media still resolves through the SAME flow as the asset-detail player
 *   (`POST assets/{id}/resolve` → signed URL) via an ExpiringUrlProvider, so any
 *   video dragged from the asset bin plays and probes correctly.
 * - Effect-owned so React StrictMode's mount → dispose → remount cycle always
 *   ends with a live runtime. Everything lives in memory only; no backend writes.
 */
export function useBlankEditorRuntime(): EditorRuntime | null {
  const [runtime, setRuntime] = useState<EditorRuntime | null>(null);

  useEffect(() => {
    let cancelled = false;
    const urlProvider = new ExpiringUrlProvider(async (id) => ({
      url: await resolvePlaybackUrl(id),
      expiresAtMs: Date.now() + URL_TTL_MS,
    }));
    const instance = new EditorRuntime({ urlProvider });
    // A single empty video track: the timeline renders a lane instead of the
    // "asset added automatically" empty hint, and bin drops land on it.
    instance.store.dispatch({
      type: 'add-track',
      track: { id: generateId('track'), kind: 'video', clipIds: [] },
    });
    // Publish asynchronously (matches useMediaLakeEditorRuntime) so we never set
    // state synchronously inside the effect body.
    void Promise.resolve().then(() => {
      if (!cancelled) setRuntime(instance);
    });

    return () => {
      cancelled = true;
      instance.dispose();
      setRuntime(null);
    };
  }, []);

  return runtime;
}
