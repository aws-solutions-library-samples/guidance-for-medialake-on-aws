/**
 * Checks added when ticket 05 took ticket 11 in: the asset id guard at the render sink and the
 * tab-building path (recheck should-fix 1), and the trailing slash on an asset path (N01).
 */
import { render, screen } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

const loads = vi.hoisted(() => [] as string[]);
vi.mock('@/features/chat/runtime/ChatAssetCard', () => ({
  ChatAssetCard: ({ assetId }: { assetId: string }) => {
    loads.push(assetId);
    return <div data-testid="asset-card">{assetId}</div>;
  },
}));

import { ResultsArea } from '@/spaces/agents/src/ResultsArea';
import { tabRequestOfAction } from '@/spaces/agents/src/navActions';
import {
  EMPTY_PREFS,
  buildTabs,
  openRequest,
  viewOf,
  type TabRequest,
  type TabsView,
} from '@/spaces/agents/src/tabRules';
import type { SessionTabs } from '@/spaces/agents/src/useSessionTabs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));

const BAD = ['..', '../../users', 'a/b', 'a?b#c', '%2e%2e', ''];
const bad = (id: string): TabRequest => ({ tool: 'get_asset', args: { asset_id: id } });

describe('the tab-building path refuses a bad asset id', () => {
  it.each(BAD)('openRequest with %j changes nothing', (id) => {
    expect(openRequest(EMPTY_PREFS, viewOf([]), bad(id), undefined, 'x1')).toEqual(EMPTY_PREFS);
  });

  it.each(BAD)('an in-memory extra tab with %j is not built', (id) => {
    expect(buildTabs([], [{ id: 'x1', request: bad(id) }]).tabs).toEqual([]);
  });

  it('a good id is built and opened', () => {
    expect(buildTabs([], [{ id: 'x1', request: bad('A1') }]).tabs).toHaveLength(1);
    expect(openRequest(EMPTY_PREFS, viewOf([]), bad('A1'), undefined, 'x1').extra).toHaveLength(1);
  });
});

describe('the render sink refuses a bad asset id', () => {
  const fakeTabs = (request: TabRequest): SessionTabs => {
    const tab = {
      id: 't1',
      kind: 'asset' as const,
      title: 'x',
      request,
      messageIds: [],
      revisions: 0,
    };
    const view: TabsView = {
      all: [tab],
      visible: [tab],
      overflow: [],
      closed: [],
      active: tab,
      byMessage: {},
    };
    return {
      view,
      loading: false,
      notSaved: false,
      select: vi.fn(),
      close: vi.fn(),
      open: vi.fn(),
      refine: vi.fn(),
    };
  };

  const renderArea = (tabs: SessionTabs) => {
    registerSpaceStrings('agents', { en: readLocale('en') });
    const manifest = JSON.parse(
      readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
    ) as SpaceManifest;
    const value: SpaceContextValue = {
      id: 'agents',
      manifest,
      subpath: '',
      navigate: vi.fn(),
      missingScopes: [],
    };
    const root = createRootRoute({
      component: () => (
        <QueryClientProvider client={new QueryClient()}>
          <SpaceContext.Provider value={value}>
            <ResultsArea tabs={tabs} />
          </SpaceContext.Provider>
        </QueryClientProvider>
      ),
    });
    const router = createRouter({
      routeTree: root,
      history: createMemoryHistory({ initialEntries: ['/'] }),
    });
    render(<RouterProvider router={router} />);
  };

  it.each(BAD)('an active asset tab with %j loads nothing and links nowhere', async (id) => {
    loads.length = 0;
    renderArea(fakeTabs(bad(id)));
    expect(await screen.findByText(readLocale('en').RESULTS.FAILED)).toBeInTheDocument();
    expect(loads).toEqual([]);
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('a good id loads its card and links to the asset', async () => {
    loads.length = 0;
    renderArea(fakeTabs(bad('A1')));
    expect(await screen.findByTestId('asset-card')).toHaveTextContent('A1');
    expect(screen.getByRole('link')).toHaveAttribute('href', '/assets/A1');
  });
});

describe('navigate to an asset path with a trailing slash (N01)', () => {
  it('opens the asset, without the slash', () => {
    expect(
      tabRequestOfAction({
        actionId: 'x',
        actionType: 'navigate',
        payload: { path: '/assets/abc/' },
      })
    ).toEqual({ tool: 'get_asset', args: { asset_id: 'abc' } });
  });
});
