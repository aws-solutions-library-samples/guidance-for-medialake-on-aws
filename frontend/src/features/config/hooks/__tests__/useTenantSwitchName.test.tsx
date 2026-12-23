/**
 * After a tenant switch made in the page, a mounted reader of the active tenant (the top bar
 * name, the switcher chip, the profile menu) shows the new tenant with no reload. Real
 * QueryClient and the real `useActiveTenant`; only the network and the token refresh are stubbed.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import { useSyncExternalStore } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
// The token refresh stores the new tenant in the session, which re-keys the frame (as AppLayout
// does with `key={tenantId}`): the readers below it remount and fetch under the new token.
const session = vi.hoisted(() => ({
  tenantId: 't-a',
  tokenTenantId: 't-a',
  listeners: new Set<() => void>(),
}));
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({
    forceTokenRefreshAndUpdate: async () => {
      await Promise.resolve();
      session.tenantId = activeOnServerId();
      session.listeners.forEach((l) => l());
      // The frame has remounted and fetched; the client's token is applied a moment later.
      await new Promise((r) => setTimeout(r, 20));
      session.tokenTenantId = session.tenantId;
    },
  }),
}));
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({ actions: { clearActiveSession: vi.fn() } }),
}));

import { useActiveTenant } from '../../api/configHooks';
import { useTenantSwitch } from '../useTenantSwitch';

let activeOnServer = { tenantId: 't-a', name: 'Tenant A' };
function activeOnServerId() {
  return activeOnServer.tenantId;
}
const names = { 't-a': 'Tenant A', 't-b': 'Tenant B' } as const;

function Name() {
  const { data } = useActiveTenant();
  return <p data-testid="name">{data?.name ?? '-'}</p>;
}

function Frame() {
  const tenantId = useSyncExternalStore(
    (cb) => {
      session.listeners.add(cb);
      return () => session.listeners.delete(cb);
    },
    () => session.tenantId
  );
  return <Name key={tenantId} />;
}

// Holds the mutation outside the keyed frame, as the switcher chip of the frame that was
// replaced does: the new reader does not re-render when the mutation settles.
function Switcher() {
  const { switchTenant } = useTenantSwitch();
  return (
    <>
      {(['t-a', 't-b'] as const).map((id) => (
        <button key={id} onClick={() => void switchTenant(id)}>
          {`to ${id}`}
        </button>
      ))}
    </>
  );
}

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Switcher />
      <Frame />
    </QueryClientProvider>
  );
}

const shown = () => screen.getByTestId('name').textContent;
const switchAndWait = async (id: string) => {
  await act(async () => {
    screen.getByRole('button', { name: `to ${id}` }).click();
    await new Promise((r) => setTimeout(r, 0));
  });
};

beforeEach(() => {
  activeOnServer = { tenantId: 't-a', name: 'Tenant A' };
  session.tenantId = 't-a';
  session.tokenTenantId = 't-a';
  get.mockReset();
  put.mockReset();
  get.mockImplementation(async () => {
    // The server answers for the tenant in the token the request was sent with.
    const answer = { tenantId: session.tokenTenantId, name: names[session.tokenTenantId as 't-a'] };
    await new Promise((r) => setTimeout(r, 5));
    return { data: answer };
  });
  put.mockImplementation(async (_p: string, b: { tenantId: keyof typeof names }) => {
    activeOnServer = { tenantId: b.tenantId, name: names[b.tenantId] };
    return { data: activeOnServer };
  });
});

describe('the tenant name after an in-page switch', () => {
  it('shows the new tenant in a mounted reader, with no reload', async () => {
    setup();
    await waitFor(() => expect(shown()).toBe('Tenant A'));
    await switchAndWait('t-b');
    await waitFor(() => expect(shown()).toBe('Tenant B'));
  });

  it('follows two switches in a row and a switch and back', async () => {
    setup();
    await waitFor(() => expect(shown()).toBe('Tenant A'));
    await switchAndWait('t-b');
    await waitFor(() => expect(shown()).toBe('Tenant B'));
    await switchAndWait('t-a');
    await waitFor(() => expect(shown()).toBe('Tenant A'));
    await switchAndWait('t-b');
    await waitFor(() => expect(shown()).toBe('Tenant B'));
  });
});
