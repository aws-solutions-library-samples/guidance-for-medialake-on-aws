import { OFREPWebProvider } from '@openfeature/ofrep-web-provider';
import { getApiAccessToken, getApiBaseUrl } from '@/shared/api';

/** How often the provider asks the Config service for a fresh list (contract section 5). */
export const RELEASE_FLAGS_POLL_INTERVAL_MS = 60_000;

/** The API base when the client has none yet: the same-origin route CloudFront serves. */
const FALLBACK_API_BASE = '/v1';

/**
 * Build the official OFREP web provider for the Config service.
 *
 * - `baseUrl` is `<API base>/config`; the provider appends `/ofrep/v1/evaluate/flags`.
 * - The bearer token is read fresh for every request, the way the API client reads it.
 * - The cache key holds the URL and nothing else. Release flags are the same for every
 *   signed-in user, tokens rotate, and no user or tenant detail is sent as context, so
 *   the saved copy in localStorage can be shared across tokens and sign-ins.
 * - A saved copy makes the provider ready at once; the network refresh follows in the
 *   background, then every 60 seconds and whenever the tab becomes visible.
 */
export function createReleaseFlagsProvider(): OFREPWebProvider {
  const apiBase = (getApiBaseUrl() ?? FALLBACK_API_BASE).replace(/\/+$/, '');

  return new OFREPWebProvider({
    baseUrl: `${apiBase}/config`,
    headersFactory: async () => {
      const token = await getApiAccessToken();
      return token ? [['Authorization', `Bearer ${token}`]] : [];
    },
    cacheKeyGenerator: ({ url, domain }) => JSON.stringify([url, domain ?? '']),
    cacheMode: 'local-cache-first',
    pollInterval: RELEASE_FLAGS_POLL_INTERVAL_MS,
  });
}
