import { DiagnosticsBus } from './diagnostics';
import { generateId } from './executor';
import type { ClipSource, EditorDocument, MediaAssetRef } from './model';
import { refKey, timeRangeMicroseconds } from '@/shared/types/ref';
import { getFirstVideoTrack, getTrackEndMs } from './selectors';
import { EditorStore } from './store';
import { MediaProbeService } from './probe';
import { ThumbnailGenerator } from './thumbnails';
import { StaticUrlProvider, type AssetUrlProvider } from './url-provider';
import { PreviewController } from './preview/controller';
import { createDirectPreviewEngine } from './preview/direct-engine';
import { createMsePreviewEngine } from './preview/mse/engine';

export interface EditorRuntimeOptions {
  doc?: EditorDocument;
  /** Defaults to a StaticUrlProvider; supply an ExpiringUrlProvider for signed URLs. */
  urlProvider?: AssetUrlProvider;
  /** Register a URL for an asset id (used by addAsset with the default provider). */
  registerUrl?: (assetId: string, url: string) => void;
}

/**
 * EditorRuntime: composes the headless services (store, media, preview,
 * diagnostics) so React components can consume them without owning edit or
 * playback semantics.
 */
/**
 * The source-media window `[inMs, outMs)` a ref cuts, clamped to the media, or null when
 * it has none: an asset is the whole media; a segment needs a time range overlapping it.
 */
export function sourceWindowMs(ref: ClipSource, mediaMs: number): [number, number] | null {
  if (ref.kind === 'asset') return [0, mediaMs];
  if (ref.extent.kind !== 'time_range') return null;
  const [startUs, endUs] = timeRangeMicroseconds(ref.extent.timeRange);
  const inMs = Math.max(0, Math.round(Number(startUs) / 1000));
  const outMs = Math.min(mediaMs, Math.round(Number(endUs) / 1000));
  return outMs > inMs ? [inMs, outMs] : null;
}

/**
 * One segment source per lane row ("insert lane"), in row order. Rows carry media
 * milliseconds; each ref is a time range on the asset.
 */
export function laneRowSources(
  assetId: string,
  rows: Array<{ startMs: number; endMs: number }>
): ClipSource[] {
  return rows
    .filter((row) => row.endMs > row.startMs)
    .map((row) => ({
      kind: 'asset_segment' as const,
      assetId,
      extent: {
        kind: 'time_range' as const,
        timeRange: {
          start_time: { value: Math.round(row.startMs), rate: 1000 },
          duration: { value: Math.round(row.endMs - row.startMs), rate: 1000 },
        },
      },
    }));
}

export class EditorRuntime {
  readonly store: EditorStore;
  readonly diagnostics: DiagnosticsBus;
  readonly urlProvider: AssetUrlProvider;
  readonly probeService: MediaProbeService;
  readonly thumbnails: ThumbnailGenerator;
  readonly preview: PreviewController;
  private readonly registerUrl?: (assetId: string, url: string) => void;
  private unsubscribeStore: () => void;
  private unsubscribePreview: () => void;

  constructor(options: EditorRuntimeOptions = {}) {
    this.diagnostics = new DiagnosticsBus();
    this.store = new EditorStore({ doc: options.doc });

    if (options.urlProvider) {
      this.urlProvider = options.urlProvider;
      this.registerUrl = options.registerUrl;
    } else {
      const provider = new StaticUrlProvider();
      this.urlProvider = provider;
      this.registerUrl = (assetId, url) => provider.set(assetId, url);
    }

    this.probeService = new MediaProbeService(this.urlProvider, this.diagnostics);
    this.thumbnails = new ThumbnailGenerator(this.urlProvider);
    this.preview = new PreviewController({
      urlProvider: this.urlProvider,
      diagnostics: this.diagnostics,
      engines: {
        'direct-clip': createDirectPreviewEngine,
        'mse-sequence': createMsePreviewEngine,
      },
    });

    // Document mutations drive incremental preview rebuilds.
    this.unsubscribeStore = this.store.subscribe((state, result) => {
      if (result) this.preview.notifyDocumentChange(state.doc, result.invalidation);
    });

    // Engine time updates drive the single logical playhead.
    this.unsubscribePreview = this.preview.subscribe((state) => {
      if (
        state.status === 'playing' &&
        Math.abs(state.currentTimeMs - this.store.getState().playheadMs) > 15
      ) {
        this.store.dispatch({ type: 'set-playhead', timeMs: state.currentTimeMs });
      }
    });
  }

  /** Mount the preview into a host element and start the session. */
  attachPreview(host: HTMLElement): void {
    this.preview.attach(host);
    void this.preview.load(this.store.getDocument());
  }

  /** Register a media asset, then probe and classify it. */
  async addAsset(input: {
    /** Stable asset identity used by the URL provider (e.g. MediaLake assetId). */
    id?: string;
    /** Direct URL registration (only with the default StaticUrlProvider). */
    url?: string;
    kind?: MediaAssetRef['kind'];
    displayName?: string;
    /** Known duration in ms, used as a fallback when probing cannot determine it. */
    knownDurationMs?: number;
  }): Promise<string> {
    const assetId = input.id ?? generateId('asset');
    if (input.url) this.registerUrl?.(assetId, input.url);
    const asset: MediaAssetRef = {
      id: assetId,
      kind: input.kind ?? 'video',
      source: 'remote',
      urlRef: input.url ?? assetId,
      displayName: input.displayName ?? assetId,
      durationMs: input.knownDurationMs,
      probeStatus: 'pending',
      previewClass: 'unknown',
    };
    this.store.dispatch({ type: 'register-asset', asset });
    try {
      const probe = await this.probeService.probe(asset);
      this.store.dispatch({
        type: 'set-asset-probe',
        assetId,
        probeStatus: 'ready',
        previewClass: probe.previewClass,
        durationMs: probe.durationMs || input.knownDurationMs,
      });
    } catch {
      this.store.dispatch({ type: 'set-asset-probe', assetId, probeStatus: 'failed' });
    }
    return assetId;
  }

  /**
   * Insert a clip cut from `ref` at the end of a video track.
   *
   * An `asset` ref inserts the whole asset; an `asset_segment` ref with a time extent
   * inserts just that window — its extent is in the asset's media time, the clip's own
   * source timebase, so nothing needs resolving. The owning asset is registered and
   * probed (its URL resolves through the same provider as the asset that opened the
   * editor), then the clip is placed at the track's end — no gap, no overlap.
   *
   * Creates a video track if none exists. Returns the new clip id, or null when nothing
   * valid could be inserted: the media has no usable duration, the extent is not a time
   * range, or the window falls outside the media.
   */
  async insertFromRef(input: {
    ref: ClipSource;
    displayName?: string;
    /** Preferred target video track; falls back to the first video track. */
    trackId?: string;
  }): Promise<string | null> {
    const { ref } = input;
    const assetId = ref.assetId;
    // Skip a redundant re-probe when the asset is already registered and ready
    // (e.g. the asset that opened the editor, or several segments of one asset).
    const existing = this.store.getDocument().assets[assetId];
    if (!existing || existing.probeStatus !== 'ready' || !existing.durationMs) {
      await this.addAsset({ id: assetId, kind: 'video', displayName: input.displayName });
    }

    const doc = this.store.getDocument();
    const mediaMs = doc.assets[assetId]?.durationMs ?? 0;
    if (mediaMs <= 0) {
      this.diagnostics.warning('ASSET_UNSUPPORTED', `Asset ${assetId} has no usable duration`);
      return null;
    }
    const window = sourceWindowMs(ref, mediaMs);
    if (!window) {
      this.diagnostics.warning(
        'ASSET_UNSUPPORTED',
        `Source ${refKey(ref)} has no time window inside the media`
      );
      return null;
    }
    const [sourceInMs, sourceOutMs] = window;

    // Resolve a target video track: the requested one (if it is a video track),
    // else the first video track, else create one.
    let trackId = input.trackId;
    const requested = trackId ? doc.tracks[trackId] : undefined;
    if (!requested || requested.kind !== 'video') {
      trackId = getFirstVideoTrack(doc)?.id;
    }
    if (!trackId) {
      trackId = generateId('track');
      this.store.dispatch({
        type: 'add-track',
        track: { id: trackId, kind: 'video', clipIds: [] },
      });
    }

    const startMs = getTrackEndMs(this.store.getDocument(), trackId);
    const clipId = generateId('clip');
    this.store.dispatch({
      type: 'insert-clip',
      clip: {
        id: clipId,
        source: ref,
        trackId,
        startMs,
        endMs: startMs + (sourceOutMs - sourceInMs),
        sourceInMs,
        sourceOutMs,
        playbackRate: 1,
      },
    });
    return clipId;
  }

  /**
   * Insert several sources in order, each after the last (a mixed bin drop inserts in
   * bin order). Sources that cannot be inserted are skipped; returns one entry per
   * input — the clip id or null — so callers can report what was left out.
   */
  async insertFromRefs(
    items: Array<{ ref: ClipSource; displayName?: string }>,
    trackId?: string
  ): Promise<Array<string | null>> {
    const out: Array<string | null> = [];
    let target = trackId;
    for (const item of items) {
      const clipId = await this.insertFromRef({ ...item, trackId: target });
      if (clipId) target = this.store.getDocument().clips[clipId]?.trackId ?? target;
      out.push(clipId);
    }
    return out;
  }

  /** Single seek entry point: keeps playhead and preview in sync. */
  seek(timeMs: number): void {
    this.store.dispatch({ type: 'set-playhead', timeMs });
    void this.preview.seek(timeMs);
  }

  dispose(): void {
    this.unsubscribeStore();
    this.unsubscribePreview();
    this.preview.dispose();
  }
}
