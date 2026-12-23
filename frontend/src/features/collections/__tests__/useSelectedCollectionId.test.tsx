/** The open collection is read from the address bar, in Console and inside Library. */
import { render, screen } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { describe, expect, it } from 'vitest';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';
import { useSelectedCollectionId } from '../useSelectedCollectionId';

const MAP = [
  { from: '/collections', to: '/s/library/collections' },
  { from: '/collections/$collectionId', to: '/s/library/collections/$collectionId' },
];

function Probe() {
  return <output data-testid="id">{String(useSelectedCollectionId())}</output>;
}

async function selectedAt(path: string, withMap: boolean) {
  const root = createRootRoute({
    component: () =>
      withMap ? (
        <PathMapProvider map={MAP}>
          <Probe />
        </PathMapProvider>
      ) : (
        <Probe />
      ),
  });
  const router = createRouter({
    routeTree: root.addChildren([
      createRoute({ getParentRoute: () => root, path: '$', component: () => null }),
    ]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  const { unmount } = render(<RouterProvider router={router} />);
  const text = (await screen.findByTestId('id')).textContent;
  unmount();
  return text;
}

describe('useSelectedCollectionId', () => {
  it('Console: the collection in the address', async () => {
    expect(await selectedAt('/collections/c1', false)).toBe('c1');
  });
  it('Console: the list and the types page select nothing', async () => {
    expect(await selectedAt('/collections', false)).toBe('null');
    expect(await selectedAt('/collections/types', false)).toBe('null');
  });
  it('Library: the collection in the Library address', async () => {
    expect(await selectedAt('/s/library/collections/c1', true)).toBe('c1');
  });
  it('Library: the list selects nothing', async () => {
    expect(await selectedAt('/s/library/collections', true)).toBe('null');
  });
  it('Console address inside a map is read as it is', async () => {
    expect(await selectedAt('/collections/c1', true)).toBe('c1');
  });
});
