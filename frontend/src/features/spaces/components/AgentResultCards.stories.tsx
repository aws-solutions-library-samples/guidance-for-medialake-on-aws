/**
 * The Agents results panel: Console's asset cards on the right of a chat column.
 *
 * Renders the Space's own `ResultCards` inside the same kind of scroll panel `ResultsArea` uses
 * (a scroller that is also given to the grid through `AppScrollProvider`), next to a stand-in
 * for the conversation. Cases: no result, one, three, fifty, a very long name, no thumbnail, and
 * a narrow window where the panel goes under the chat. No network: the action hook's queries
 * fail quietly, as in the blended-results story.
 */
import { useMemo, useState, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import manifest from '@/spaces/agents/space-manifest.json';
import en from '@/spaces/agents/locales/en.json';
import fr from '@/spaces/agents/locales/fr.json';
import i18n from '@/i18n/i18n';
import { SpaceContext, type SpaceContextValue } from '@/features/spaces/context';
import { registerSpaceStrings } from '@/features/spaces/strings';
import type { SpaceManifest } from '@/features/spaces/types';
import { ResultCards } from '@/spaces/agents/src/ResultCards';
import type { ResultHit } from '@/spaces/agents/src/resultRows';

const meta: Meta = {
  title: 'Spaces/Agents result cards',
  parameters: { layout: 'fullscreen' },
};
export default meta;
type Story = StoryObj;

const art = (hue: number) =>
  `data:image/svg+xml;utf8,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="hsl(${hue},55%,40%)"/><circle cx="160" cy="90" r="40" fill="hsl(${hue},70%,70%)"/></svg>`
  )}`;

const hit = (n: number, extra: Partial<ResultHit> = {}): ResultHit => ({
  documentKind: 'asset',
  assetId: `a${n}`,
  docId: `d${n}`,
  title: `qa-seed-clip-${n}.${n % 3 === 0 ? 'mp4' : n % 3 === 1 ? 'jpg' : 'png'}`,
  assetType: n % 3 === 0 ? 'video' : 'image',
  thumbnailPath: art((n * 37) % 360),
  createdAt: '2026-12-10T10:00:00Z',
  ...extra,
});
const many = (count: number) => Array.from({ length: count }, (_, i) => hit(i + 1));

const SPACE: SpaceContextValue = {
  id: 'agents',
  manifest: manifest as unknown as SpaceManifest,
  subpath: '',
  missingScopes: [],
  navigate: () => {},
};

function Providers({ children }: { children: ReactNode }) {
  const client = useMemo(
    () => new QueryClient({ defaultOptions: { queries: { retry: false } } }),
    []
  );
  const router = useMemo(() => {
    const root = createRootRoute({ component: () => <>{children}</> });
    const index = createRoute({ getParentRoute: () => root, path: '/', component: () => null });
    return createRouter({
      routeTree: root.addChildren([index]),
      history: createMemoryHistory({ initialEntries: ['/'] }),
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <QueryClientProvider client={client}>
      <SpaceContext.Provider value={SPACE}>
        <RouterProvider router={router} />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

function Panel({ hits }: { hits: ResultHit[] }) {
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  return (
    <div className="flex h-screen flex-col bg-[var(--color-background)] lg:flex-row">
      <section className="flex min-h-0 min-w-0 flex-[3] flex-col justify-end gap-2 p-4 text-sm text-[var(--color-text-secondary)] lg:flex-1">
        <p>Chat stands here.</p>
        <p data-testid="opened">{opened ? `opened ${opened}` : 'nothing opened'}</p>
      </section>
      <section
        aria-label="Results"
        className="flex min-h-0 min-w-0 flex-[2] flex-col border-t border-[var(--surface-border)] lg:flex-1 lg:border-l lg:border-t-0"
      >
        <div ref={setScroller} className="min-h-0 flex-1 overflow-y-auto p-3">
          <AppScrollProvider value={scroller}>
            <ResultCards hits={hits} canOpen={() => true} onOpenAsset={setOpened} />
          </AppScrollProvider>
        </div>
      </section>
    </div>
  );
}

const frame = (hits: ResultHit[]): Story => ({
  render: () => {
    registerSpaceStrings('agents', { en, fr });
    void i18n.changeLanguage(new URLSearchParams(window.location.search).get('lng') ?? 'en');
    return (
      <Providers>
        <Panel hits={hits} />
      </Providers>
    );
  },
});

export const NoResults: Story = frame([]);
export const OneResult: Story = frame(many(1));
export const ThreeResults: Story = frame(many(3));
export const FiftyResults: Story = frame(many(50));
export const LongNameAndNoThumbnail: Story = frame([
  hit(1, { title: `${'a-very-long-file-name-'.repeat(8)}.mp4`, assetType: 'video' }),
  hit(2, { thumbnailPath: undefined }),
  hit(3),
]);
export const NarrowWindow: Story = {
  ...frame(many(6)),
  parameters: { viewport: { defaultViewport: 'mobile1' } },
};
