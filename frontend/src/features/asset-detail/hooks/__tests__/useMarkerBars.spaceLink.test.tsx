/**
 * A story band on the player opens the story's entity page. Inside a Space that re-hosts the
 * pages (Library) the address is the Space's; with no path map it is Console's.
 */
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  RouterContextProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import type { MarkerArgs } from '@byomakase/omakase-player';
import type {
  MarkerBarHandle,
  MarkerBarHost,
  MarkerTrackHandle,
} from '@/shared/player/MarkerBarRegistry';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';

const barsQueryMock = vi.fn();
vi.mock('../../api/segments', async () => {
  const actual = await vi.importActual<typeof import('../../api/segments')>('../../api/segments');
  return { ...actual, useMarkerBars: () => barsQueryMock() };
});

import { useMarkerBars } from '../useMarkerBars';

class FakeTrack implements MarkerTrackHandle {
  readonly items: { id: string }[] = [];
  constructor(
    readonly id: string,
    readonly label: string
  ) {}
  get timedItems() {
    return this.items;
  }
  addTimedItems(items: MarkerArgs[]) {
    for (let i = 0; i < items.length; i += 1) this.items.push({ id: `m${i}` });
  }
  deleteTimedItems() {}
}
class FakeBar implements MarkerBarHandle {
  listener: ((event: { type: 'item-click'; data: unknown }) => void) | undefined;
  constructor(readonly barId: string) {}
  setVisibility() {}
  subscribe(listener: (event: { type: 'item-click'; data: unknown }) => void) {
    this.listener = listener;
    return () => {
      this.listener = undefined;
    };
  }
}
class FakeHost implements MarkerBarHost {
  readonly bars: FakeBar[] = [];
  createTrack(label: string): MarkerTrackHandle {
    return new FakeTrack('t', label);
  }
  setTrackColor() {}
  setMarkerColor() {}
  setMarkerActive() {}
  clearMarkerStyles() {}
  clearTrackStyle() {}
  async createBar(_t: string, config: { id: string }) {
    const bar = new FakeBar(config.id);
    this.bars.push(bar);
    return bar;
  }
  removeBar() {}
  removeTrack() {}
}

const BAR_ID = 'audio.transcript:production';
const bar = () => ({
  id: BAR_ID,
  namespace: 'audio.transcript',
  alias: 'production',
  visibilityKey: 'audio.transcript',
  label: 'Transcript',
  group: 'Audio',
  order: 1,
  version: 3,
  colorToken: 'speech',
  colorOverride: null,
  markerCount: 2,
  flattenedCount: 0,
  levels: null,
  editable: true,
  editEndpoint: 'assets/ast-1/segments',
  editableFields: ['label'],
  defaultVisible: true,
});

async function clickStoryBand(withMap: boolean) {
  const root = createRootRoute();
  const router = createRouter({
    routeTree: root.addChildren([
      createRoute({ getParentRoute: () => root, path: '$', component: () => null }),
    ]),
    history: createMemoryHistory({ initialEntries: ['/start'] }),
  });
  await router.load();
  const host = new FakeHost();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <RouterContextProvider router={router}>
      {withMap ? (
        <PathMapProvider
          map={[{ from: '/metadata/entities/$entityId', to: '/s/library/entities/$entityId' }]}
        >
          {children}
        </PathMapProvider>
      ) : (
        children
      )}
    </RouterContextProvider>
  );
  renderHook(() => useMarkerBars({ assetId: 'ast-1', host, onSeek: vi.fn(), enabled: true }), {
    wrapper,
  });
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  await act(async () => {
    host.bars[0].listener?.({
      type: 'item-click',
      data: { segmentId: 's1', barId: BAR_ID, startMs: 0, linkEntityId: 'e/1' },
    });
  });
  await act(async () => router.load());
  return router.state.location.pathname;
}

beforeEach(() => barsQueryMock.mockReturnValue({ data: [bar()], isLoading: false }));

describe('useMarkerBars: a story band opens its entity', () => {
  it('in Library, on the Library address', async () => {
    expect(await clickStoryBand(true)).toBe('/s/library/entities/e%2F1');
  });
  it('with no map, on Console’s address', async () => {
    expect(await clickStoryBand(false)).toBe('/metadata/entities/e%2F1');
  });
});
