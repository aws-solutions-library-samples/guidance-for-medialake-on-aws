/**
 * The `POST /assets/{id}/resolve` contract, pinned on both sides.
 *
 * Observed on a dev environment: every asset detail page rendered "Failed to load image"
 * with `VALIDATION_ERROR` / HTTP 400 in the console, on an asset that had an
 * ACTIVE `proxy/viewing` representation. Two independent drifts, from the same
 * Asset Service standardisation that the frontend was never migrated onto:
 *
 * 1. **Request.** The resolver takes `accepts` — an ordered preference list — and
 *    rejects a singular `purpose` outright: `400 "accepts: Field required"`.
 * 2. **Response.** It returns `components[]` + `primaryComponentId`, not a single
 *    top-level `location` / `component`.
 *
 * Fixing only (1) would have converted a loud 400 into a silent empty URL, which
 * is why both are asserted here. The payloads below are taken from the live
 * response for asset `01a036edfd62_aa77f4c828bd`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const post = vi.fn();
// Partial mock: `@/shared/api` also exports `createQueryKeys`, which this
// module's sibling `keys.ts` calls at import time. Replacing the whole module
// breaks that import chain before any test runs.
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, post: (...args: unknown[]) => post(...args) } };
});

const { resolvePlayback } = await import('../playback');

const ASSET = '01a036edfd62_aa77f4c828bd';
const S3_URI =
  's3://ex2-dev-derived-1234567-us-east-1/tenant/default/assets/01a036edfd62_aa77f4c828bd/rep.webp';

/** The live shape: components is a LIST, each with its own location. */
function resolved(
  over: {
    delivery?: string;
    signed_url?: string;
    primaryComponentId?: string;
    components?: unknown[];
  } = {}
) {
  return {
    data: {
      representationId: 'rep-654fbbc1',
      purpose: 'proxy/viewing',
      purposeRequested: ['proxy/viewing'],
      structure: 'single_file',
      primaryComponentId: over.primaryComponentId ?? 'comp-adb79174',
      componentCount: 1,
      components: over.components ?? [
        {
          component_id: 'comp-adb79174',
          role: 'primary',
          kind: 'image',
          format: 'webp',
          location: {
            uri: S3_URI,
            delivery: over.delivery ?? 'presigned',
            signed_url: over.signed_url ?? 'https://example.test/signed.webp',
            storage_class: 'STANDARD',
            storage_status: 'available',
          },
        },
      ],
    },
  };
}

beforeEach(() => {
  post.mockReset();
});

describe('resolvePlayback request', () => {
  it('sends accepts as a list, never a singular purpose', async () => {
    post.mockResolvedValueOnce(resolved());

    await resolvePlayback(ASSET);

    // Proxy only for a caller that cannot play TAMS (see sourcePlayback.test.ts for one
    // that can).
    expect(post).toHaveBeenCalledWith(`assets/${ASSET}/resolve`, {
      accepts: ['proxy/viewing'],
    });
    // The old field is what produced 400 "accepts: Field required".
    expect(post.mock.calls[0][1]).not.toHaveProperty('purpose');
  });

  it('passes an explicit purpose through as the single accepts entry', async () => {
    post.mockResolvedValueOnce(resolved());

    await resolvePlayback(ASSET, 'still/thumbnail');

    expect(post).toHaveBeenCalledWith(`assets/${ASSET}/resolve`, {
      accepts: ['still/thumbnail'],
    });
  });

  it('pins an exact version by representationVersionId, with no integer version', async () => {
    post.mockResolvedValueOnce(resolved());

    await resolvePlayback(ASSET, 'proxy/viewing', {
      pinned: { representationId: 'rep-1', versionId: 'ver-9' },
    });

    expect(post).toHaveBeenCalledWith(`assets/${ASSET}/resolve`, {
      accepts: ['proxy/viewing'],
      constraints: { representationId: 'rep-1', representationVersionId: 'ver-9' },
    });
    expect(JSON.stringify(post.mock.calls[0][1])).not.toContain('representationVersion"');
  });
});

describe('resolvePlayback response', () => {
  it('reads the location and format off the components list', async () => {
    post.mockResolvedValueOnce(resolved());

    const result = await resolvePlayback(ASSET);

    expect(result.url).toBe('https://example.test/signed.webp');
    expect(result.format).toBe('webp');
    expect(result.representationId).toBe('rep-654fbbc1');
    expect(result.s3Uri).toBe(S3_URI);
  });

  it('picks the component NAMED by primaryComponentId, not the first', async () => {
    // A package has no meaningful "first"; reading [0] is how a caller ends up
    // serving an arbitrary track.
    post.mockResolvedValueOnce(
      resolved({
        primaryComponentId: 'comp-second',
        components: [
          {
            component_id: 'comp-first',
            format: 'wav',
            location: { uri: 's3://b/a.wav', delivery: 'presigned', signed_url: 'https://x/a.wav' },
          },
          {
            component_id: 'comp-second',
            format: 'mp4',
            location: { uri: 's3://b/v.mp4', delivery: 'presigned', signed_url: 'https://x/v.mp4' },
          },
        ],
      })
    );

    const result = await resolvePlayback(ASSET);

    expect(result.format).toBe('mp4');
    expect(result.url).toBe('https://x/v.mp4');
  });

  it('exchanges a managed cloudfront URL for a signed one when cross-origin', async () => {
    // `cdn.test` is not the test origin and no dev media proxy is configured, so
    // the managed URL is genuinely cross-origin and must be signed.
    post
      .mockResolvedValueOnce(
        resolved({ delivery: 'cloudfront', signed_url: 'https://cdn.test/media/image/k.webp' })
      )
      .mockResolvedValueOnce({ data: { url: 'https://cdn.test/media/image/k.webp?Signature=x' } });

    const result = await resolvePlayback(ASSET);

    expect(post).toHaveBeenLastCalledWith('media/sign-url', {
      url: 'https://cdn.test/media/image/k.webp',
    });
    expect(result.url).toBe('https://cdn.test/media/image/k.webp?Signature=x');
  });

  it('loads a same-origin managed URL directly, skipping the sign-url hop', async () => {
    // In production the SPA and /media/* share one CloudFront domain, so the
    // managed URL is same-origin as the app and loads under the media-session
    // cookie. No second call.
    const sameOrigin = `${window.location.origin}/media/proxy/tenant/default/v.mp4`;
    post.mockResolvedValueOnce(resolved({ delivery: 'cloudfront', signed_url: sameOrigin }));

    const result = await resolvePlayback(ASSET);

    // Only the resolve call happened — no media/sign-url exchange.
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls.some((c) => c[0] === 'media/sign-url')).toBe(false);
    expect(result.url).toBe(sameOrigin);
  });

  /**
   * The URL must be ABSOLUTE, and this assertion is the defect it was written for.
   *
   * This returned `pathname + search` — same origin, so every FETCH of it behaved
   * identically, which is why it looked harmless. But Omakase parses the URL before it
   * fetches it: its format detection runs `new URL(url).pathname` to read the extension,
   * a relative URL makes that throw (`Failed to parse URL /media/proxy/…` in the
   * console), and the probe then yields NO format candidates. Its remaining probes are a
   * cookie-gated HEAD request and a metadata read, so when those also failed the player
   * had no format at all, could not select an engine, and rendered black.
   *
   * Absolute restores the candidate list (`.mp4` → [MP4, MP4_AUDIO]), which is what the
   * library falls back on when the later probes fail.
   */
  it('returns an ABSOLUTE same-origin URL, because consumers parse it and not just fetch it', async () => {
    const sameOrigin = `${window.location.origin}/media/proxy/tenant/default/v.mp4?v=2`;
    post.mockResolvedValueOnce(resolved({ delivery: 'cloudfront', signed_url: sameOrigin }));

    const result = await resolvePlayback(ASSET);

    expect(result.url.startsWith('/')).toBe(false);
    expect(() => new URL(result.url)).not.toThrow();
    expect(new URL(result.url).pathname).toBe('/media/proxy/tenant/default/v.mp4');
    // The query survives — a signature/version rides there.
    expect(new URL(result.url).search).toBe('?v=2');
    // Still the app's own origin, so the cookie and the cache key are unchanged.
    expect(new URL(result.url).origin).toBe(window.location.origin);
  });

  it('returns an empty url rather than throwing when nothing resolved', async () => {
    post.mockResolvedValueOnce({ data: { representationId: 'rep-1', components: [] } });

    const result = await resolvePlayback(ASSET);

    expect(result.url).toBe('');
    expect(result.format).toBe('');
  });
});

describe('resolvePlayback on a live-source asset', () => {
  it('plays the store as TAMS from the one resolve, with no 404 first', async () => {
    post.mockResolvedValueOnce({
      data: {
        representationId: null,
        purpose: 'source/original',
        components: [],
        playback: {
          kind: 'tams',
          live: true,
          url: `media/tams/${ASSET}/sources/s-1`,
          windowSeconds: 3600,
        },
      },
    });

    const result = await resolvePlayback(ASSET, undefined, { tams: true });

    expect(post).toHaveBeenCalledTimes(1);
    expect(result.format).toBe('tams');
    expect(result.live).toBe(true);
    expect(result.url).toMatch(new RegExp(`/v1/media/tams/${ASSET}/sources/s-1$`));
    expect(result.source?.load).toEqual({ duration: 3600 });
    expect(result.representationId).toBe('');
  });

  it('keeps the 404 for an ordinary asset without a proxy', async () => {
    const unavailable = Object.assign(new Error('No representation satisfies the request'), {
      status: 404,
      code: 'REPRESENTATION_UNAVAILABLE',
    });
    post.mockRejectedValueOnce(unavailable);
    await expect(resolvePlayback(ASSET)).rejects.toBe(unavailable);
    expect(post).toHaveBeenCalledTimes(1);
  });
});

describe('sourcePlaybackQuery (the route loader prefetch)', () => {
  it('fills the cache entry useSourcePlayback reads, with one resolve', async () => {
    const { QueryClient } = await import('@tanstack/react-query');
    const { sourcePlaybackQuery } = await import('../playback');
    const { assetDetailKeys } = await import('../keys');
    post.mockResolvedValueOnce({
      data: {
        playback: {
          kind: 'tams',
          live: true,
          url: `media/tams/${ASSET}/flows/f-1?include_timerange=true`,
          windowSeconds: 3600,
        },
      },
    });
    const client = new QueryClient();

    await client.prefetchQuery(sourcePlaybackQuery(ASSET, 'live'));

    expect(post).toHaveBeenCalledTimes(1);
    const cached = client.getQueryData<{ url: string }>(
      assetDetailKeys.playback(ASSET, 'source-tams:live')
    );
    expect(cached?.url).toMatch(/\/flows\/f-1\?include_timerange=true$/);
  });
});

describe('TAMS descriptor URLs as Omakase reads them', () => {
  // Omakase 1.2.1 (dist `extractApiEndpointAndId`): the endpoint is everything before
  // `/flows/{id}` or `/sources/{id}`, and its second flow read is `${endpoint}/flows/${id}?include_timerange=true`.
  const omakaseEndpoint = (url: string) => url.match(/^(.+)\/(flows|sources)\/([^/]+)$/)?.[1];

  it('gives Omakase a flow URL byte-identical to its own second flow read', async () => {
    post.mockResolvedValueOnce({
      data: {
        playback: {
          kind: 'tams',
          live: true,
          url: `media/tams/${ASSET}/flows/f-1?include_timerange=true`,
          windowSeconds: 3600,
        },
      },
    });

    const result = await resolvePlayback(ASSET, undefined, { tams: true });

    const endpoint = omakaseEndpoint(result.url);
    expect(endpoint).toMatch(new RegExp(`/v1/media/tams/${ASSET}$`));
    expect(`${endpoint}/flows/f-1?include_timerange=true`).toBe(result.url);
  });

  it('loads a derived asset from its rendition flow over the cut range', async () => {
    const timerange = '[1794605566:0_1794609166:0)';
    post.mockResolvedValueOnce({
      data: {
        playback: {
          kind: 'tams',
          live: false,
          url: `media/tams/${ASSET}/flows/cut-flow?include_timerange=true`,
          timerange,
          origin: '1794605566:0',
        },
      },
    });

    const result = await resolvePlayback(ASSET, undefined, { tams: true });

    expect(result.format).toBe('tams');
    expect(omakaseEndpoint(result.url)).toMatch(new RegExp(`/v1/media/tams/${ASSET}$`));
    expect(result.source?.load).toEqual({ timerange });
    expect(result.source?.originSeconds).toBe(1794605566);
  });
});
