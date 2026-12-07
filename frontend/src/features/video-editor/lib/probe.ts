import type { DiagnosticsBus } from './diagnostics';
import type { MediaAssetRef } from './model';
import { fetchLeadingBytes, inspectMp4 } from './mp4-inspect';
import type { AssetUrlProvider } from './url-provider';

export interface AssetProbeResult {
  assetId: string;
  durationMs: number;
  width?: number;
  height?: number;
  container: string;
  videoCodec?: string;
  audioCodec?: string;
  hasAudio: boolean;
  previewClass: 'compatible-sequence' | 'requires-direct';
  thumbnailMode: 'video-element' | 'deferred';
  warnings: string[];
}

export interface MediaProbeOptions {
  /** Bytes fetched for container inspection. */
  headByteCount?: number;
  /** Timeout for metadata loading via the media element. */
  metadataTimeoutMs?: number;
}

function hasMseSupport(): boolean {
  return typeof MediaSource !== 'undefined' && typeof MediaSource.isTypeSupported === 'function';
}

/** Probe media metadata using a detached <video> element. */
function probeWithVideoElement(
  url: string,
  timeoutMs: number
): Promise<{ durationMs: number; width: number; height: number }> {
  return new Promise((resolve, reject) => {
    const video = document.createElement('video');
    video.preload = 'metadata';
    video.muted = true;
    const cleanup = () => {
      video.removeAttribute('src');
      video.load();
    };
    const timer = setTimeout(() => {
      cleanup();
      reject(new Error('Metadata load timed out'));
    }, timeoutMs);
    video.addEventListener(
      'loadedmetadata',
      () => {
        clearTimeout(timer);
        const result = {
          durationMs: Number.isFinite(video.duration) ? Math.round(video.duration * 1000) : 0,
          width: video.videoWidth,
          height: video.videoHeight,
        };
        cleanup();
        resolve(result);
      },
      { once: true }
    );
    video.addEventListener(
      'error',
      () => {
        clearTimeout(timer);
        cleanup();
        reject(new Error(`Media element error: ${video.error?.message ?? 'unknown'}`));
      },
      { once: true }
    );
    video.src = url;
  });
}

/**
 * Media probe service: resolves the URL, inspects container bytes, loads
 * metadata, classifies preview compatibility, and caches results.
 *
 * Classification is conservative: only fragmented MP4 in an MSE-capable
 * browser is marked `compatible-sequence`; everything else falls back to
 * direct playback.
 */
export class MediaProbeService {
  private cache = new Map<string, AssetProbeResult>();
  private inFlight = new Map<string, Promise<AssetProbeResult>>();

  constructor(
    private readonly urlProvider: AssetUrlProvider,
    private readonly diagnostics?: DiagnosticsBus,
    private readonly options: MediaProbeOptions = {}
  ) {}

  getCached(assetId: string): AssetProbeResult | undefined {
    return this.cache.get(assetId);
  }

  invalidate(assetId: string): void {
    this.cache.delete(assetId);
  }

  async probe(asset: MediaAssetRef): Promise<AssetProbeResult> {
    const cached = this.cache.get(asset.id);
    if (cached) return cached;
    const inFlight = this.inFlight.get(asset.id);
    if (inFlight) return inFlight;

    const promise = this.doProbe(asset).finally(() => this.inFlight.delete(asset.id));
    this.inFlight.set(asset.id, promise);
    return promise;
  }

  private async doProbe(asset: MediaAssetRef): Promise<AssetProbeResult> {
    const warnings: string[] = [];
    try {
      const url = await this.urlProvider.get(asset.id);

      // Stage 1: container inspection (best effort; CORS may block Range reads).
      let container = 'unknown';
      let fragmented = false;
      try {
        const head = await fetchLeadingBytes(url, this.options.headByteCount ?? 65_536);
        const inspection = inspectMp4(head);
        if (inspection.isMp4) {
          container = 'mp4';
          fragmented = inspection.fragmented;
        }
      } catch (e) {
        warnings.push(`Container inspection unavailable: ${(e as Error).message}`);
      }

      // Stage 2: metadata via media element (images skip this).
      let durationMs = asset.durationMs ?? 0;
      let width: number | undefined;
      let height: number | undefined;
      if (asset.kind !== 'image') {
        try {
          const meta = await probeWithVideoElement(url, this.options.metadataTimeoutMs ?? 15_000);
          durationMs = meta.durationMs || durationMs;
          width = meta.width || undefined;
          height = meta.height || undefined;
        } catch (e) {
          warnings.push(`Metadata probe failed: ${(e as Error).message}`);
        }
      }

      // Stage 3: conservative compatibility classification.
      const previewClass: AssetProbeResult['previewClass'] =
        asset.kind === 'video' && container === 'mp4' && fragmented && hasMseSupport()
          ? 'compatible-sequence'
          : 'requires-direct';

      const result: AssetProbeResult = {
        assetId: asset.id,
        durationMs,
        width,
        height,
        container,
        hasAudio: asset.kind !== 'image',
        previewClass,
        thumbnailMode: asset.kind === 'video' ? 'video-element' : 'deferred',
        warnings,
      };
      this.cache.set(asset.id, result);
      this.diagnostics?.emit({ type: 'asset-probed', assetId: asset.id, previewClass });
      if (previewClass === 'requires-direct' && asset.kind === 'video') {
        this.diagnostics?.warning(
          'ASSET_INCOMPATIBLE_FOR_SEQUENCE_PREVIEW',
          `Asset ${asset.id} will use direct preview (container=${container}, fragmented=${fragmented})`
        );
      }
      return result;
    } catch (e) {
      this.diagnostics?.error(
        'ASSET_PROBE_FAILED',
        `Probe failed for ${asset.id}: ${(e as Error).message}`
      );
      throw e;
    }
  }
}
