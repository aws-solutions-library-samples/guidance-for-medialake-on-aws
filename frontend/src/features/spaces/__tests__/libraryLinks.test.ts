/**
 * Inside Library no link or navigate call lands on a Console address for a page Library has.
 *
 * The shared pages name Console's addresses; Library's path map moves them. Two kinds of
 * check, one per way this could break:
 *
 * - The map, group by group, with the real constants the pages use (every group of links the
 *   count found: literal `to`, route constants, hrefs, search state, the breadcrumb).
 * - A scan of the source: a shared page that imports the router's own `Link` or `useNavigate`,
 *   or draws a plain anchor to a Library page, would bypass the map.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  mapHref,
  mapOptions,
  mapRoute,
  unmapHref,
} from '@/shared/components/navigation/spaceLinks';
import {
  COLLECTIONS_LIST_PATH,
  COLLECTION_DETAIL_ROUTE,
  COLLECTION_TYPES_PATH,
} from '@/features/collections/paths';
import { executionStatusHref } from '@/features/entities/view-renderer/workflowLaunch';
import { buildSearchHref } from '@/features/search/url-state';
import { LIBRARY_PATHS, pageOf } from '../../../../../extensions/spaces/library/1.0.0/src/paths';

const map = LIBRARY_PATHS;
const lib = (to: string, params?: Record<string, string>) => mapRoute(map, to, params);

describe('every group of links the pages draw, in Library', () => {
  it('asset detail (32 literal to= and navigate sites)', () => {
    expect(lib('/assets/$assetId', { assetId: 'a1' })).toBe('/s/library/assets/a1');
  });
  it('entity detail (17)', () => {
    expect(lib('/metadata/entities/$entityId', { entityId: 'e1' })).toBe('/s/library/entities/e1');
  });
  it('entities list (6)', () => {
    expect(lib('/metadata/entities')).toBe('/s/library/entities');
  });
  it('assets list (3, with the trailing slash the route id has)', () => {
    expect(lib('/assets')).toBe('/s/library/assets');
    expect(lib('/assets/')).toBe('/s/library/assets');
  });
  it('search (the URL state helper and the TopBar-style navigate)', () => {
    expect(lib('/search')).toBe('/s/library/search');
    // A saved search replays through `buildSearchHref`: its target maps, its state and search stay.
    const replay = mapOptions(map, buildSearchHref({ query: 'cats' }));
    expect(replay.to).toBe('/s/library/search');
    expect(replay.search).toEqual({ q: 'cats' });
    expect(replay.state).toBeDefined();
  });
  it('collection route constants (detail 6, list 3)', () => {
    expect(lib(COLLECTION_DETAIL_ROUTE, { collectionId: 'c1' })).toBe('/s/library/collections/c1');
    expect(lib(COLLECTIONS_LIST_PATH)).toBe('/s/library/collections');
  });
  it('plain hrefs: lineage, breadcrumb, the saved-asset link in chat', () => {
    expect(mapHref(map, '/assets/a1')).toBe('/s/library/assets/a1');
    expect(mapHref(map, '/assets/a%201')).toBe('/s/library/assets/a%201');
    expect(mapHref(map, '/search')).toBe('/s/library/search');
    expect(mapHref(map, '/assets')).toBe('/s/library/assets');
  });
  it('an href with a representation query (pipeline outputs)', () => {
    expect(mapHref(map, '/assets/a1?representation=r1')).toBe(
      '/s/library/assets/a1?representation=r1'
    );
  });
  it('the link-action route of a collection', () => {
    expect(mapHref(map, '/collections/c1')).toBe('/s/library/collections/c1');
  });
  it('navigate({ href }) and navigate({ to, search }) keep their search', () => {
    expect(mapOptions(map, { href: '/assets/a1?t=3' })).toEqual({
      href: '/s/library/assets/a1?t=3',
    });
    expect(mapOptions(map, { to: '/search', search: { q: 'x' } }).search).toEqual({ q: 'x' });
  });
  it('the address bar reads back as the shared page expects (collection selection)', () => {
    expect(unmapHref(map, '/s/library/collections/c1')).toBe('/collections/c1');
    expect(unmapHref(map, '/s/library/collections')).toBe('/collections');
    expect(unmapHref(map, '/s/library/assets/a1')).toBe('/assets/a1');
    expect(unmapHref(null, '/collections/c1')).toBe('/collections/c1');
  });
});

describe('pages Library does not have keep their address', () => {
  it.each([
    ['/workflows/executions'],
    [executionStatusHref('x1')],
    ['/settings/permissions'],
    ['/settings/connectors/c1'],
    ['/workflows/canvas/p1'],
    ['/review/r1'],
    ['/assets/a1/edit'],
    ['/assets/duplicate-review'],
    [COLLECTION_TYPES_PATH],
    ['/collections/orphaned'],
  ])('%s', (href) => {
    expect(mapHref(map, href)).toBeNull();
  });
  it('a route pattern for them is not mapped either', () => {
    expect(lib('/assets/$assetId/edit', { assetId: 'a' })).toBeNull();
    expect(lib('/workflows/executions')).toBeNull();
  });
});

describe('Library routes', () => {
  it.each([
    ['', { page: 'root' }],
    ['search', { page: 'search' }],
    ['assets', { page: 'assets' }],
    ['assets/a1', { page: 'asset', id: 'a1' }],
    ['assets/a%201/', { page: 'asset', id: 'a 1' }],
    ['collections', { page: 'collections' }],
    ['collections/c1', { page: 'collection', id: 'c1' }],
    ['entities', { page: 'entities' }],
    ['entities/e1', { page: 'entity', id: 'e1' }],
    ['search/x', { page: 'not-found' }],
    ['assets/a1/edit', { page: 'not-found' }],
    ['settings', { page: 'not-found' }],
    ['assets/%E0%A4%A', { page: 'not-found' }],
  ])('%j', (subpath, expected) => {
    expect(pageOf(subpath)).toEqual(expected);
  });
  it('every address the map gives is a page Library serves', () => {
    for (const { to } of map) {
      const subpath = to.replace('/s/library/', '').replace(/\$\w+/, 'x');
      expect(pageOf(subpath).page).not.toBe('not-found');
    }
  });
});

// --- the source scan -------------------------------------------------------------------

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '../../..');
const SCANNED = [
  'features/search',
  'features/assets',
  'features/collections',
  'features/entities',
  'features/asset-detail',
];
const SCANNED_FILES = [
  'features/asset-bin/components/AssetBinPanel.tsx',
  'features/chat/hooks/useApplyUiAction.ts',
  'features/chat/parts/PartRenderer.tsx',
  'features/chat/runtime/GeneratedMediaSaveRow.tsx',
  'shared/components/assets/AssetShowcase.tsx',
  'shared/components/cards/actions/useAssetCardActions.tsx',
  'shared/components/cards/actions/useEntityCardActions.tsx',
  'shared/components/collections/CollectionShowcase.tsx',
];

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name !== '__tests__') walk(path, out);
    } else if (/\.(ts|tsx)$/.test(name) && !/\.(test|stories)\./.test(name)) {
      out.push(path);
    }
  }
  return out;
}

const files = [
  ...SCANNED.flatMap((d) => walk(join(SRC, d))),
  ...SCANNED_FILES.map((f) => join(SRC, f)),
];

describe('the shared pages go through the path map', () => {
  it('scans a real set of files', () => {
    expect(files.length).toBeGreaterThan(300);
  });

  it("no file takes `Link` or `useNavigate` from the router's own module", () => {
    const offenders = files.filter((file) => {
      const text = readFileSync(file, 'utf8');
      return [...text.matchAll(/import\s*\{([^}]*)\}\s*from\s*'@tanstack\/react-router'/g)].some(
        (m) =>
          m[1].split(',').some((s) => /^(type\s+)?(Link|useNavigate)(\s+as\s+\w+)?$/.test(s.trim()))
      );
    });
    expect(offenders.map((f) => relative(SRC, f))).toEqual([]);
  });

  it('no plain anchor draws a Library address with a Console path', () => {
    const offenders = files.filter((file) =>
      /<a\b[^>]*\bhref=\{?[`'"]\/(assets|search|collections|metadata\/entities)\b/.test(
        readFileSync(file, 'utf8').replace(/\n/g, ' ')
      )
    );
    expect(offenders.map((f) => relative(SRC, f))).toEqual([]);
  });

  it('a router.navigate or history.push in these files maps its target', () => {
    const calls = files.flatMap((file) =>
      [
        ...readFileSync(file, 'utf8').matchAll(
          /(router|routerRef\.current)\.(navigate|history\.push)\(/g
        ),
      ].map(() => relative(SRC, file))
    );
    // Each of these maps through `mapOptions` / `mapHref` (read in the file).
    expect([...new Set(calls)].sort()).toEqual([
      'features/asset-detail/hooks/useMarkerBars.ts',
      'features/collections/actions/useCollectionActions.ts',
    ]);
    for (const f of [
      'features/asset-detail/hooks/useMarkerBars.ts',
      'features/collections/actions/useCollectionActions.ts',
    ]) {
      expect(readFileSync(join(SRC, f), 'utf8')).toMatch(/mapOptions|mapHref/);
    }
  });
});
