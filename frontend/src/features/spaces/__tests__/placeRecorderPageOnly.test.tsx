/**
 * The place recorder does not save an address that names a conversation which exists in the page
 * only (a failed first create, or a first send not made yet): the saved place would name a
 * conversation the server does not have. The real router (memory history), the real recorder and
 * the real chat store run; the API and the Space registry are stubbed.
 */
import { act, render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const { put } = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, put } };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string) => k }),
  default: { t: (k: string) => k },
  i18n: { t: (k: string) => k },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('../registry', () => ({
  spaceRegistry: {
    ids: () => ['agents', 'library'],
    has: (id: string) => ['agents', 'library'].includes(id),
    manifest: async (id: string) => ({ id, name: id }),
  },
}));

import { loadOnce, resetSpaceLoads } from '../spaceLoads';
import type { SpaceRegistry } from '../registry';
import { PLACE_PAUSE_MS, usePlaceRecorder } from '../usePlaceRecorder';
import { getChatState } from '@/features/chat/store/chatStore';

function Recorder() {
  usePlaceRecorder();
  return null;
}

const user: MediaLakeUser = {
  userId: 'u1',
  tenantId: 't1',
  email: 'u@example.com',
  scopes: ['*:*'],
};
let router: ReturnType<typeof makeRouter>;

function Harness() {
  return (
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <UserContext.Provider value={user}>
        <Recorder />
      </UserContext.Provider>
    </QueryClientProvider>
  );
}

function makeRouter(path: string) {
  const root = createRootRoute({ component: Harness });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  return createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
}

const registry = {
  load: async (id: string) => ({ manifest: { id }, locales: {} }),
} as unknown as SpaceRegistry;

async function start(path: string) {
  resetSpaceLoads();
  await Promise.all(['library', 'agents'].map((id) => loadOnce(registry, id)));
  router = makeRouter(path);
  render(<RouterProvider router={router} />);
  await act(async () => {
    await router.load();
  });
}
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  put.mockReset();
  put.mockResolvedValue({});
});
afterEach(() => {
  vi.useRealTimers();
});

describe('the place recorder and a conversation that exists in the page only', () => {
  it('control: Agents at a conversation the server has is saved with its address', async () => {
    await start('/s/agents/real-1');
    await wait(PLACE_PAUSE_MS * 2);
    expect(put.mock.calls.some((c) => JSON.stringify(c[1]).includes('/s/agents/real-1'))).toBe(
      true
    );
  });

  it('Agents at a page-only conversation is not saved', async () => {
    const id = getChatState().actions.openLaunchConversation();
    await start(`/s/agents/${id}`);
    await wait(PLACE_PAUSE_MS * 2);
    const named = put.mock.calls.filter(
      (c) => JSON.stringify(c[0]).includes(id) || JSON.stringify(c[1]).includes(id)
    );
    expect(named).toEqual([]);
  });
});
