import { act, render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  navigate: vi.fn(),
  redirect: vi.fn((options: unknown) => options),
  session: { status: 'AUTHENTICATED' },
  location: {
    pathname: '/assets',
    href: '/assets?view=grid#selected',
  },
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: unknown) => ({ options }),
  redirect: mocks.redirect,
  useNavigate: () => mocks.navigate,
  useLocation: () => mocks.location,
}));

vi.mock('@/features/config/components/TenantResolutionGate', () => ({
  TenantResolutionGate: () => null,
}));

vi.mock('../store/authStore', () => ({
  getAuthSession: () => mocks.session,
  useAuthSession: () => mocks.session,
}));

import { AuthStateWatcher } from '../components/AuthStateWatcher';
import { Route } from '../../../routes/_layout';

type RouteWithBeforeLoad = {
  options: {
    beforeLoad: (context: { location: { href: string } }) => Promise<void>;
  };
};

const beforeLoad = (Route as unknown as RouteWithBeforeLoad).options.beforeLoad;

describe('protected navigation redirects', () => {
  beforeEach(() => {
    mocks.navigate.mockReset();
    mocks.redirect.mockClear();
    mocks.session.status = 'AUTHENTICATED';
    mocks.location.pathname = '/assets';
    mocks.location.href = '/assets?view=grid#selected';
  });

  it('uses the router destination href and replaces stale protected history', async () => {
    mocks.session.status = 'UNAUTHENTICATED';

    await expect(beforeLoad({ location: { href: '/assets?view=grid#selected' } })).rejects.toEqual({
      to: '/login',
      search: { redirect: '/assets?view=grid#selected' },
      replace: true,
    });
  });

  it('preserves the route guard bare-root omission', async () => {
    mocks.session.status = 'UNAUTHENTICATED';

    await expect(beforeLoad({ location: { href: '/' } })).rejects.toEqual({
      to: '/login',
      search: { redirect: undefined },
      replace: true,
    });
  });

  it('AuthStateWatcher preserves search and hash with typed login navigation', async () => {
    mocks.session.status = 'AUTHENTICATED';
    const view = render(<AuthStateWatcher />);

    mocks.session.status = 'UNAUTHENTICATED';
    await act(async () => {
      view.rerender(<AuthStateWatcher />);
    });

    expect(mocks.navigate).toHaveBeenCalledWith({
      to: '/login',
      search: { redirect: '/assets?view=grid#selected' },
      replace: true,
    });
  });

  it.each(['/LOGIN', '/login/'])(
    'does not replace an already resolved login route %s',
    async (path) => {
      mocks.location.pathname = path;
      mocks.location.href = `${path}?mode=reset#form`;
      mocks.session.status = 'AUTHENTICATED';
      const view = render(<AuthStateWatcher />);

      mocks.session.status = 'UNAUTHENTICATED';
      await act(async () => {
        view.rerender(<AuthStateWatcher />);
      });

      expect(mocks.navigate).not.toHaveBeenCalled();
    }
  );
});
