/**
 * Console's rail draws no brand of its own: the Spaces shell bar draws it once, top left, for
 * every page. The rail keeps its menu.
 */
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/connectors/components/ConnectorsNavBadge', () => ({
  ConnectorsNavBadge: () => null,
}));

import { LeftMenuSidebar } from '../LeftMenuSidebar';

function renderRail() {
  const user: MediaLakeUser = {
    userId: 'u1',
    tenantId: 't1',
    email: 'u@example.com',
    scopes: ['*:*'],
  };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={new QueryClient()}>
        <UserContext.Provider value={user}>
          <LeftMenuSidebar />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const page = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([page]),
    history: createMemoryHistory({ initialEntries: ['/'] }),
  });
  render(<RouterProvider router={router} />);
}

describe('Console left rail', () => {
  it('has no brand mark and no product name, and keeps its menu', async () => {
    renderRail();
    const rail = await screen.findByRole('navigation');
    const aside = rail.closest('aside')!;
    expect(aside.querySelector('a[aria-label="APP.TITLE"]')).toBeNull();
    expect(aside.textContent).not.toContain('APP.TITLE');
    expect(aside.querySelector('svg path[d="m8 3 4 8 5-5 5 15H2L8 3z"]')).toBeNull();
    expect(rail.querySelectorAll('a').length).toBeGreaterThan(0);
  });
});
