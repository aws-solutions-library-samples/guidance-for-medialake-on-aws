/**
 * BlendedResults — the blended-search acceptance surface, rendered in a real browser.
 *
 * The plan's acceptance criterion for the blended list is explicit: it is verified in a
 * BROWSER, not by asserting class names. A prior fix in this repo passed its
 * class-name assertions and did nothing visible, so the unit tests here cover
 * behaviour (`toResultRows` keys, facet plumbing) and this file covers layout.
 *
 * The fixture below is a VERBATIM capture of `POST /search` on a dev environment
 * (`q="dividend OR video OR meeting"`, `pageSize: 8`, tenant `default`), trimmed to the
 * fields the types declare. Nothing is invented: the two merged transcript chunks, the
 * seven and four contributors behind them, the asset row that also matched, and the
 * counts/merge report are the real numbers that response carried. Hand-written props
 * would let the layout be verified against a page shape the backend never sends —
 * notably the case that matters most here, where one asset owns every row.
 *
 * `ContentResultList` needs router and query context (`useNavigate`, the favorites query
 * behind `useAssetCardActions`, the realtime subscription in `useAssetStatusLive`), which
 * the global preview decorator does not supply. Both are provided per-story rather than
 * globally: every other story in the repo renders without them, and a memory router in
 * `preview.tsx` would silently swallow navigation bugs in stories that should not route
 * at all. The queries fail in Storybook — there is no API and no session — and that is
 * intentional: it proves the list renders its rows without waiting on either.
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  useRouterState,
} from '@tanstack/react-router';
import { ContentResultList, toSegmentCardData } from './ContentResultList';
import { CardConfigProvider, SegmentCard } from '@/shared/components/cards';
import { SearchResultsSummary } from './SearchResultsSummary';
import type {
  ContentSearchItem,
  MomentSearchItem,
  SearchCounts,
  SearchMergeReport,
} from '../types';

// ── The captured test-deployment page ───────────────────────────────────────────────────

/**
 * Global and exact, computed after the authorization filter.
 *
 * Note `byDocumentKind` sums to 12 while `segments` is 11: `segments` is every
 * non-asset document, and `matchedDocuments` is the raw tally including the asset.
 */
const COUNTS: SearchCounts = {
  byDocumentKind: { observation: 8, chunk: 3, asset: 1 },
  assets: 1,
  segments: 11,
  matchedDocuments: 12,
};

/**
 * RESULT-SET scoped. 11 contributing documents collapsed to 2 moment rows.
 *
 * These are the WIRE field names. This fixture previously used `momentsOnPage`/
 * `contributorsOnPage`/`scope: 'page'`, which the server has never sent — so the story
 * rendered a merge note that production could not, and the invented names looked correct
 * because the type declared them too.
 */
const MERGE: SearchMergeReport = {
  applied: true,
  scope: 'resultSet',
  maxSpanSeconds: 30.0,
  moments: 2,
  contributors: 11,
  rowsRemoved: 9,
};

const ITEMS: ContentSearchItem[] = [
  {
    documentKind: 'segment',
    assetId: '019fe961b217_e1376530d843',
    docId:
      'default:019fe961b217_e1376530d843:audio.transcript:6:b6e64045-51b4-5beb-a33d-9f6ad933e542',
    score: 1.241895,
    segmentId: 'b6e64045-51b4-5beb-a33d-9f6ad933e542',
    namespace: 'audio.transcript',
    startMs: 15000,
    endMs: 39000,
    label:
      'dividend by twelve percent questions followed from analysts the meeting closed on time a written summary will circulate',
    assetTitle: 'qa-auto-video-bars.mp4',
    assetType: 'video',
    status: 'active',
    sourceSegmentIds: [
      '79892063-8fc7-5b8e-85a7-b723c6e78ba1',
      'd61a1fb4-fe02-5b0d-ab84-0899a9f61553',
      '20052a97-b10e-5f94-950e-d96f8fe75c3b',
      'a831f487-1452-521b-b56c-0732dc564070',
    ],
    merged: true,
    // Seven documents, spanning both kinds: the merge keeps the highest-scoring
    // contributor's own kind (`chunk` here) rather than a synthetic one.
    contributors: [
      {
        segmentId: 'b6e64045-51b4-5beb-a33d-9f6ad933e542',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 15000,
        endMs: 35000,
        label:
          'dividend by twelve percent questions followed from analysts the meeting closed on time a written summary will circulate',
        score: 1.241895,
      },
      {
        segmentId: '79892063-8fc7-5b8e-85a7-b723c6e78ba1',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 15000,
        endMs: 19000,
        label: 'dividend by twelve percent',
        speaker: 'speaker_1',
        score: 0.94007605,
      },
      {
        segmentId: '20052a97-b10e-5f94-950e-d96f8fe75c3b',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 25000,
        endMs: 29000,
        label: 'the meeting closed on time',
        speaker: 'speaker_1',
        score: 0.73521495,
      },
      {
        segmentId: 'd61a1fb4-fe02-5b0d-ab84-0899a9f61553',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 20000,
        endMs: 24000,
        label: 'questions followed from analysts',
        speaker: 'speaker_0',
        score: 0.025132976,
      },
      {
        segmentId: 'a831f487-1452-521b-b56c-0732dc564070',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 30000,
        endMs: 34000,
        label: 'a written summary will circulate',
        speaker: 'speaker_0',
        score: 0.024196167,
      },
      {
        segmentId: '308b9003-4b9f-5302-934b-d780a9984913',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 35000,
        endMs: 39000,
        label: 'the next review is in spring',
        speaker: 'speaker_1',
        score: 0.023326686,
      },
      {
        segmentId: 'b5711903-9041-5f34-a276-0a6f2d64b174',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 30000,
        endMs: 39000,
        label: 'a written summary will circulate the next review is in spring',
        score: 0.019773852,
      },
    ],
    contributingNamespaces: ['audio.transcript'],
  },
  {
    documentKind: 'segment',
    assetId: '019fe961b217_e1376530d843',
    docId:
      'default:019fe961b217_e1376530d843:audio.transcript:6:f5dd5771-63fa-51a9-8eec-8712f4453fb7',
    score: 1.2196417,
    segmentId: 'f5dd5771-63fa-51a9-8eec-8712f4453fb7',
    namespace: 'audio.transcript',
    startMs: 0,
    endMs: 20000,
    label:
      'the chair opened the meeting revenue was ahead of plan the board raised the quarterly dividend by twelve percent',
    assetTitle: 'qa-auto-video-bars.mp4',
    assetType: 'video',
    status: 'active',
    sourceSegmentIds: [
      '73967d3d-ccf1-5b48-bbdc-7b8a12c4470a',
      '8c9ee2cd-97a0-5c26-b639-dc4c7a0534d3',
      '59196469-d4ee-588f-b1a9-8210a81086a5',
      '79892063-8fc7-5b8e-85a7-b723c6e78ba1',
    ],
    merged: true,
    contributors: [
      {
        segmentId: 'f5dd5771-63fa-51a9-8eec-8712f4453fb7',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 0,
        endMs: 20000,
        label:
          'the chair opened the meeting revenue was ahead of plan the board raised the quarterly dividend by twelve percent',
        score: 1.2196417,
      },
      {
        segmentId: '73967d3d-ccf1-5b48-bbdc-7b8a12c4470a',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 0,
        endMs: 4000,
        label: 'the chair opened the meeting',
        speaker: 'speaker_0',
        score: 0.73521495,
      },
      {
        segmentId: '59196469-d4ee-588f-b1a9-8210a81086a5',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 10000,
        endMs: 14000,
        label: 'the board raised the quarterly',
        speaker: 'speaker_0',
        score: 0.024196167,
      },
      {
        segmentId: '8c9ee2cd-97a0-5c26-b639-dc4c7a0534d3',
        namespace: 'audio.transcript',
        documentKind: 'segment',
        startMs: 5000,
        endMs: 9000,
        label: 'revenue was ahead of plan',
        speaker: 'speaker_1',
        score: 0.024196167,
      },
    ],
    contributingNamespaces: ['audio.transcript'],
  },
  {
    // The SAME asset the two moments belong to, matching on its own text and scoring
    // well below them — the interleaving this projection exists to make possible.
    documentKind: 'asset',
    assetId: '019fe961b217_e1376530d843',
    docId: 'default:019fe961b217_e1376530d843',
    score: 0.034569673,
    title: 'qa-auto-video-bars.mp4',
    assetType: 'video',
    format: 'mov,mp4,m4a,3gp,3g2,mj2',
    status: 'active',
    tags: [],
    createdAt: '2026-08-10T01:55:21.751780Z',
  },
];

const StorySlot = createContext<ReactNode>(null);

/**
 * The root route renders whatever the decorator put in the slot, plus the current
 * location.
 *
 * The readout is there because pressing a row is half of what this story verifies and
 * the memory router leaves no trace of it: the address bar never changes, and the
 * asset route renders nothing. Without it a row whose press handler silently did
 * nothing would look identical to one that routed correctly.
 */
function SlottedStory() {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  return (
    <>
      <p className="mb-3 font-mono text-xs text-text-tertiary" data-testid="story-location">
        {pathname}
      </p>
      {useContext(StorySlot)}
    </>
  );
}

const rootRoute = createRootRoute({ component: SlottedStory });
// Declared so `navigate({ to: '/assets/$assetId' })` from a row resolves instead of
// throwing on an unknown route. It renders nothing: leaving the story is not the thing
// under test, and a real asset page here would need the whole app shell.
const assetRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/assets/$assetId',
  component: () => null,
});

function WithAppContext({ children }: { children: ReactNode }) {
  const router = useMemo(
    () =>
      createRouter({
        routeTree: rootRoute.addChildren([assetRoute]),
        history: createMemoryHistory({ initialEntries: ['/'] }),
      }),
    []
  );
  // `retry: false` so the favorites/status queries fail once instead of backing off
  // for the life of the story.
  const queryClient = useMemo(
    () => new QueryClient({ defaultOptions: { queries: { retry: false } } }),
    []
  );

  return (
    <StorySlot.Provider value={children}>
      <QueryClientProvider client={queryClient}>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any -- the memory
            router is not the app's registered router type, and typing it as such would
            require the generated route tree. */}
        <RouterProvider router={router as any} />
      </QueryClientProvider>
    </StorySlot.Provider>
  );
}

const meta: Meta<typeof ContentResultList> = {
  title: 'Search/BlendedResults',
  component: ContentResultList,
  parameters: { layout: 'fullscreen' },
  decorators: [
    (Story) => (
      <WithAppContext>
        <div className="min-h-screen bg-background p-6">
          <div className="mx-auto max-w-4xl">
            <Story />
          </div>
        </div>
      </WithAppContext>
    ),
  ],
};

export default meta;

/**
 * The whole surface as a test deployment returned it: per-kind counts, the page-scoped merge
 * note, two merged moment rows and the asset row, in one relevance order.
 */
export const LivePage: StoryObj = {
  render: () => (
    <div className="flex flex-col gap-4">
      <SearchResultsSummary counts={COUNTS} merge={MERGE} />
      <ContentResultList items={ITEMS} />
    </div>
  ),
};

/**
 * A moment card on its own, at three widths, to check the poster keeps its 16:9 box and
 * the matched text clamps rather than growing the card.
 *
 * No `posterUrl` is supplied, so this also covers the placeholder path — audio assets
 * and anything ingested without a transcode have no filmstrip to draw from.
 */
export const MomentCardWidths: StoryObj = {
  render: () => {
    const moment = ITEMS[0] as MomentSearchItem;
    return (
      <div className="flex flex-wrap gap-6">
        {['w-[320px]', 'w-[240px]', 'w-[180px]'].map((width) => (
          <div key={width} className={width}>
            <CardConfigProvider screenContext="search" orientation="vertical">
              <SegmentCard data={toSegmentCardData(moment, moment.docId ?? 'story-moment')} />
            </CardConfigProvider>
          </div>
        ))}
      </div>
    );
  },
};

/**
 * Both counts named at zero moments.
 *
 * "5 assets · 0 moments" is the point: omitting the empty half reads as if moments
 * were never searched, and a user who expected transcript hits has no way to tell the
 * difference. Counts here are a plausible variation on the captured shape, not a
 * capture — the seeded corpus cannot produce an asset-only page for this query.
 */
export const NoMomentsMatched: StoryObj = {
  render: () => (
    <div className="flex flex-col gap-4">
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 5 }, assets: 5, segments: 0, matchedDocuments: 5 }}
        merge={{ applied: true, scope: 'resultSet', moments: 0, contributors: 0, rowsRemoved: 0 }}
      />
      <ContentResultList items={ITEMS.filter((item) => item.documentKind === 'asset')} />
    </div>
  ),
};
