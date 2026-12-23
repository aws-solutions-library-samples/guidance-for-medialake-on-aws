/**
 * A fetch that answers from fixtures, and the API client pointed at it. Matched on
 * `METHOD path?query`; a hit is wrapped as `{ status: 'success', data }`, a miss is a 404.
 *
 * Several installs can be live at once (a docs page mounts every story of a file). One
 * replacement of `fetch` serves them all: each request is tried against every live table,
 * newest first. The first install saves the real `fetch`; the last uninstall puts it back, in
 * whatever order they go.
 */
import { initializeApiClient, resetApiClient } from '@/shared/api';

export interface MockResponse {
  match: RegExp;
  data: unknown;
  status?: number;
}

const BASE_URL = 'https://api.example.invalid/v1';

/** Live fixture tables, oldest first. */
const live: MockResponse[][] = [];
let realFetch: typeof fetch | null = null;

function mockFetch(input: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) {
  const request = input instanceof Request ? input : null;
  const url = new URL(request ? request.url : String(input));
  const method = (request?.method ?? init?.method ?? 'GET').toUpperCase();
  const key = `${method} ${url.pathname}${url.search}`;
  const hit = [...live]
    .reverse()
    .flat()
    .find((r) => r.match.test(key));
  const body = hit
    ? JSON.stringify({ status: 'success', data: hit.data })
    : JSON.stringify({
        status: 'error',
        error: { code: 'NOT_FOUND', message: `No fixture for ${key}` },
      });
  return Promise.resolve(
    new Response(body, {
      status: hit ? (hit.status ?? 200) : 404,
      headers: { 'content-type': 'application/json' },
    })
  );
}

export function installMockApi(responses: MockResponse[]): () => void {
  if (live.length === 0) {
    realFetch = globalThis.fetch;
    globalThis.fetch = mockFetch as typeof fetch;
    initializeApiClient({
      baseUrl: BASE_URL,
      getAccessToken: async () => 'story-token',
      refreshTokens: async () => 'story-token',
      onAuthFailure: () => {},
    });
  }
  const table = [...responses];
  live.push(table);
  let done = false;
  return () => {
    if (done) return;
    done = true;
    live.splice(live.indexOf(table), 1);
    if (live.length === 0 && realFetch) {
      globalThis.fetch = realFetch;
      realFetch = null;
      resetApiClient();
    }
  };
}
