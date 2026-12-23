/**
 * The search page remembers its address for the asset page's crumb. In Library the address is
 * `/s/library/search...`; what is stored is the page's own `/search...`, so the crumb maps it
 * into whichever Space it is drawn in, and a Console reader never follows a Library address.
 */
import { render } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it } from 'vitest';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';
import { getLastSearchHref } from '../lastSearchHref';
import { useRememberSearchHref } from '../useRememberSearchHref';

const MAP = [{ from: '/search', to: '/s/library/search' }];

function Remember() {
  useRememberSearchHref();
  return null;
}

async function mountAt(path: string, withMap: boolean) {
  const root = createRootRoute({
    component: () =>
      withMap ? (
        <PathMapProvider map={MAP}>
          <Remember />
        </PathMapProvider>
      ) : (
        <Remember />
      ),
  });
  const router = createRouter({
    routeTree: root.addChildren([
      createRoute({ getParentRoute: () => root, path: '$', component: () => null }),
    ]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  await router.load();
  await new Promise((resolve) => setTimeout(resolve, 20));
}

beforeEach(() => sessionStorage.clear());

describe('useRememberSearchHref', () => {
  it('in Library: stores the search page address, query, filters and hash kept', async () => {
    await mountAt('/s/library/search?q=cats&f=%7B%22a%22%3A1%7D#top', true);
    expect(getLastSearchHref()).toBe('/search?q=cats&f=%7B%22a%22%3A1%7D#top');
  });
  it('in Console: stores the address as it is', async () => {
    await mountAt('/search?q=dogs', false);
    expect(getLastSearchHref()).toBe('/search?q=dogs');
  });
  it('another page is not stored (a navigation away in flight)', async () => {
    await mountAt('/s/library/assets/a1', true);
    expect(getLastSearchHref()).toBeNull();
  });
});
