/**
 * The path map: shared pages name Console's addresses; inside a host Space they land in the
 * host's. Without a map nothing changes.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { InAppLink } from '../InAppLink';
import { useNavigateBack } from '../useNavigateBack';
import {
  Link,
  PathMapProvider,
  mapHref,
  mapOptions,
  mapRoute,
  useNavigate,
  type PathMap,
} from '../spaceLinks';

const MAP: PathMap = [
  { from: '/search', to: '/s/library/search' },
  { from: '/assets', to: '/s/library/assets' },
  { from: '/assets/$assetId', to: '/s/library/assets/$assetId', reserved: ['duplicate-review'] },
  { from: '/collections', to: '/s/library/collections' },
  {
    from: '/collections/$collectionId',
    to: '/s/library/collections/$collectionId',
    reserved: ['types', 'orphaned'],
  },
  { from: '/metadata/entities', to: '/s/library/entities' },
  { from: '/metadata/entities/$entityId', to: '/s/library/entities/$entityId' },
];

describe('mapRoute', () => {
  it.each([
    ['/search', undefined, '/s/library/search'],
    ['/assets', undefined, '/s/library/assets'],
    ['/assets/', undefined, '/s/library/assets'],
    ['/assets/$assetId', { assetId: 'a 1' }, '/s/library/assets/a%201'],
    ['/collections', undefined, '/s/library/collections'],
    ['/collections/$collectionId', { collectionId: 'c1' }, '/s/library/collections/c1'],
    ['/metadata/entities', undefined, '/s/library/entities'],
    ['/metadata/entities/$entityId', { entityId: 'e1' }, '/s/library/entities/e1'],
  ])('%s -> %s', (to, params, expected) => {
    expect(mapRoute(MAP, to, params)).toBe(expected);
  });

  it('leaves a page the host does not have, and a missing param, unmapped', () => {
    expect(mapRoute(MAP, '/workflows/executions')).toBeNull();
    expect(mapRoute(MAP, '/settings/permissions')).toBeNull();
    expect(mapRoute(MAP, '/assets/$assetId/edit', { assetId: 'a' })).toBeNull();
    expect(mapRoute(MAP, '/assets/$assetId', {})).toBeNull();
  });
});

describe('mapHref', () => {
  it('keeps search and hash', () => {
    expect(mapHref(MAP, '/assets/a1?representation=r1#x')).toBe(
      '/s/library/assets/a1?representation=r1#x'
    );
    expect(mapHref(MAP, '/search?q=cat')).toBe('/s/library/search?q=cat');
  });
  it('does not take another page for an id', () => {
    expect(mapHref(MAP, '/assets/duplicate-review')).toBeNull();
    expect(mapHref(MAP, '/collections/types')).toBeNull();
    expect(mapHref(MAP, '/collections/orphaned')).toBeNull();
    expect(mapHref(MAP, '/workflows')).toBeNull();
  });
  it('matches the address without case, as the router does', () => {
    expect(mapHref(MAP, '/Assets/a1')).toBe('/s/library/assets/a1');
    expect(mapHref(MAP, '/METADATA/entities/e1')).toBe('/s/library/entities/e1');
  });
  it('maps an encoded id as it stands', () => {
    expect(mapHref(MAP, '/assets/a%2Fb')).toBe('/s/library/assets/a%2Fb');
  });
});

describe('mapOptions', () => {
  it('passes everything through without a map', () => {
    const o = { to: '/assets/$assetId', params: { assetId: 'a' } };
    expect(mapOptions(null, o)).toBe(o);
  });
  it('maps href and to, keeps search', () => {
    expect(mapOptions(MAP, { href: '/assets/a1' })).toEqual({ href: '/s/library/assets/a1' });
    expect(mapOptions(MAP, { to: '/search', search: { q: 'x' } })).toEqual({
      to: '/s/library/search',
      params: undefined,
      search: { q: 'x' },
    });
  });
});

function Probe() {
  const navigate = useNavigate();
  return (
    <div>
      <Link to="/assets/$assetId" params={{ assetId: 'a1' }}>
        link-asset
      </Link>
      <Link to="/settings/permissions">link-settings</Link>
      <button
        type="button"
        onClick={() =>
          void navigate({ to: '/metadata/entities/$entityId', params: { entityId: 'e1' } })
        }
      >
        go-entity
      </button>
    </div>
  );
}

function renderProbe(withMap: boolean) {
  const root = createRootRoute({ component: () => <Outlet /> });
  const page = (path: string) =>
    createRoute({
      getParentRoute: () => root,
      path,
      component: () => (
        <div data-testid="at">
          {path}
          {path === '/start' &&
            (withMap ? (
              <PathMapProvider map={MAP}>
                <Probe />
              </PathMapProvider>
            ) : (
              <Probe />
            ))}
        </div>
      ),
    });
  const router = createRouter({
    routeTree: root.addChildren([
      page('/start'),
      page('/assets/$assetId'),
      page('/s/library/assets/$assetId'),
      page('/metadata/entities/$entityId'),
      page('/s/library/entities/$entityId'),
      page('/settings/permissions'),
    ]),
    history: createMemoryHistory({ initialEntries: ['/start'] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

afterEach(() => cleanup());

describe('Link and useNavigate', () => {
  it('with a map: asset and entity land in the host, settings stay', async () => {
    renderProbe(true);
    const a = await screen.findByText('link-asset');
    expect(a.getAttribute('href')).toBe('/s/library/assets/a1');
    expect(screen.getByText('link-settings').getAttribute('href')).toBe('/settings/permissions');
    fireEvent.click(screen.getByText('go-entity'));
    await waitFor(() =>
      expect(screen.getByTestId('at').textContent).toContain('/s/library/entities/$entityId')
    );
  });

  it('without a map: Console addresses, as today', async () => {
    const router = renderProbe(false);
    const a = await screen.findByText('link-asset');
    expect(a.getAttribute('href')).toBe('/assets/a1');
    fireEvent.click(screen.getByText('go-entity'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/metadata/entities/e1'));
  });
});

describe('the other ways in: InAppLink and Back', () => {
  function Extras() {
    const back = useNavigateBack({ to: '/assets' } as never);
    return (
      <div>
        <InAppLink href="/assets/a9?t=2">plain</InAppLink>
        <button type="button" onClick={back}>
          back
        </button>
      </div>
    );
  }
  function renderExtras(withMap: boolean) {
    const root = createRootRoute({ component: () => <Outlet /> });
    const route = (path: string, body?: React.ReactNode) =>
      createRoute({ getParentRoute: () => root, path, component: () => <div>{body ?? path}</div> });
    const router = createRouter({
      routeTree: root.addChildren([
        route(
          '/start',
          withMap ? (
            <PathMapProvider map={MAP}>
              <Extras />
            </PathMapProvider>
          ) : (
            <Extras />
          )
        ),
        route('/assets'),
        route('/s/library/assets'),
      ]),
      history: createMemoryHistory({ initialEntries: ['/start'] }),
    });
    render(<RouterProvider router={router} />);
    return router;
  }

  it('an in-app anchor shows and opens the host address', async () => {
    renderExtras(true);
    expect((await screen.findByText('plain')).getAttribute('href')).toBe(
      '/s/library/assets/a9?t=2'
    );
  });
  it('an in-app anchor is unchanged without a map', async () => {
    renderExtras(false);
    expect((await screen.findByText('plain')).getAttribute('href')).toBe('/assets/a9?t=2');
  });
  it('Back from a cold open falls back to the host address', async () => {
    const router = renderExtras(true);
    fireEvent.click(await screen.findByText('back'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets'));
  });
  it('Back from a cold open falls back to the Console address without a map', async () => {
    const router = renderExtras(false);
    fireEvent.click(await screen.findByText('back'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/assets'));
  });
});
