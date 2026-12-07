/**
 * URL lifecycle. Remote assets (e.g. signed CloudFront / pre-signed S3 URLs)
 * are accessed through this abstraction rather than directly in components,
 * so expiry/refresh is handled centrally.
 */
export interface AssetUrlProvider {
  get(assetId: string): Promise<string>;
  refresh(assetId: string): Promise<string>;
}

/** Provider backed by a static map (local files, object URLs, samples). */
export class StaticUrlProvider implements AssetUrlProvider {
  private urls: Map<string, string>;

  constructor(urls: Record<string, string> = {}) {
    this.urls = new Map(Object.entries(urls));
  }

  set(assetId: string, url: string): void {
    this.urls.set(assetId, url);
  }

  async get(assetId: string): Promise<string> {
    const url = this.urls.get(assetId);
    if (!url) throw new Error(`No URL registered for asset: ${assetId}`);
    return url;
  }

  async refresh(assetId: string): Promise<string> {
    return this.get(assetId);
  }
}

export interface SignedUrlFetcher {
  (assetId: string): Promise<{ url: string; expiresAtMs?: number }>;
}

/**
 * Provider for expiring signed URLs. Caches until near expiry, refreshes
 * on demand. `refresh()` always re-fetches (used after a 403 or media error).
 */
export class ExpiringUrlProvider implements AssetUrlProvider {
  private cache = new Map<string, { url: string; expiresAtMs?: number }>();

  constructor(
    private readonly fetcher: SignedUrlFetcher,
    /** Safety margin before expiry at which a cached URL is considered stale. */
    private readonly expirySlackMs = 30_000
  ) {}

  async get(assetId: string): Promise<string> {
    const cached = this.cache.get(assetId);
    if (
      cached &&
      (cached.expiresAtMs === undefined || cached.expiresAtMs - this.expirySlackMs > Date.now())
    ) {
      return cached.url;
    }
    return this.refresh(assetId);
  }

  async refresh(assetId: string): Promise<string> {
    const entry = await this.fetcher(assetId);
    this.cache.set(assetId, entry);
    return entry.url;
  }
}
