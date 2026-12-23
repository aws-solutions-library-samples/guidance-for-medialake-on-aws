/**
 * The launch mark a tile press sets (O5): it ends with the visit to the Space it names, React's
 * dev-only remount of the same Space keeps it, and a tenant switch or a sign-out drops it.
 * The REAL chat store, the REAL auth store and the REAL `ActiveSpaceId` run.
 */
import { StrictMode } from 'react';
import { act, render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { ActiveSpaceId } from '../components/ActiveSpaceId';
import { getChatState } from '@/features/chat/store/chatStore';
import { getAuthActions } from '@/features/auth/store/authStore';

const tokens = () =>
  ({
    accessToken: 'a',
    idToken: 'i',
    refreshToken: 'r',
    expiresAt: Date.now() + 3600_000,
  }) as never;
const user = (id: string, tenantId: string) =>
  ({ id, email: `${id}@example.com`, tenantId, teams: [], roles: [] }) as never;

const mark = () => getChatState().launchSpaceId;
const tick = () => act(async () => new Promise((r) => setTimeout(r, 0)));

beforeEach(() => {
  getAuthActions().reset();
  getAuthActions().setAuthenticated(user('u1', 't1'), tokens());
  getChatState().actions.clearLaunch();
});

describe('the launch mark ends with the visit', () => {
  it('is dropped when the Space it names is left for another', async () => {
    getChatState().actions.markLaunch('agents');
    const view = render(
      <ActiveSpaceId key="agents" id="agents">
        <div />
      </ActiveSpaceId>
    );
    await tick();
    expect(mark()).toBe('agents');
    view.rerender(
      <ActiveSpaceId key="library" id="library">
        <div />
      </ActiveSpaceId>
    );
    await tick();
    expect(mark()).toBeNull();
  });

  it("is kept through React's dev-only unmount and remount of the same Space", async () => {
    getChatState().actions.markLaunch('library');
    render(
      <StrictMode>
        <ActiveSpaceId id="library">
          <div />
        </ActiveSpaceId>
      </StrictMode>
    );
    await tick();
    expect(mark()).toBe('library');
  });

  it('is dropped when the Space is left for a screen with no Space (the launcher, /me)', async () => {
    getChatState().actions.markLaunch('library');
    const view = render(
      <ActiveSpaceId id="library">
        <div />
      </ActiveSpaceId>
    );
    view.unmount();
    await tick();
    expect(mark()).toBeNull();
  });
});

describe('the launch mark reaches only the Space it names', () => {
  it('is dropped when another Space mounts first', () => {
    getChatState().actions.markLaunch('library');
    render(
      <ActiveSpaceId id="agents">
        <div />
      </ActiveSpaceId>
    );
    expect(mark()).toBeNull();
  });

  it('is kept when the Space it names mounts', () => {
    getChatState().actions.markLaunch('library');
    render(
      <ActiveSpaceId id="library">
        <div />
      </ActiveSpaceId>
    );
    expect(mark()).toBe('library');
  });

  it('is dropped by back or forward (a history pop is never a tile press)', () => {
    getChatState().actions.markLaunch('library');
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(mark()).toBeNull();
  });
});

describe('a new identity drops the mark', () => {
  it('on a tenant switch', () => {
    getChatState().actions.markLaunch('library');
    getAuthActions().refreshAuthenticated(user('u1', 't2'), tokens());
    expect(mark()).toBeNull();
  });

  it('on a sign-out', () => {
    getChatState().actions.markLaunch('library');
    getAuthActions().reset();
    expect(mark()).toBeNull();
  });

  it('but not on a token refresh for the same user and tenant', () => {
    getChatState().actions.markLaunch('library');
    getAuthActions().refreshAuthenticated(user('u1', 't1'), tokens());
    expect(mark()).toBe('library');
  });
});
