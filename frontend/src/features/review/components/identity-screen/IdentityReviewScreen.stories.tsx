/**
 * Identity review screen, rendered in a real browser.
 *
 * The unit tests next door cover behaviour (which decisions are offered, what a key does,
 * what is sent). This file covers what the screen LOOKS like, at a viewport, without a
 * login: the question list, a person card beside an unnamed cluster, the evidence, and the
 * decision bar under them.
 *
 * No network and no MSW: every hook here reads through TanStack Query, so the story seeds
 * the query cache under the exact keys the hooks use. All names are made up.
 */

import { createContext, useContext, useMemo, useState, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';

import { createMongoAbility } from '@casl/ability';
import { AbilityContext } from '@/authorization/ability';
import type { AppAbility } from '@/authorization/types';
import { entityKeys } from '@/features/entities/api';
import { assetTitleQueryKey } from '@/features/entities/api/assetTitles';
import { createQueryKeys } from '@/shared/api';
import { userDirectoryKey } from '@/shared/hooks/useUserLabels';
import type { IdentityProposalFilters, IdentityProposalPayload, Review } from '../../types/review';

// The same root and factory `useIdentityProposals` builds its keys from.
const identityKeys = createQueryKeys<IdentityProposalFilters>('reviews');
import { IdentityReviewScreen } from './IdentityReviewScreen';

/** A flat tile standing in for a face crop or a photo. */
function tile(hue: number): string {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96"><rect width="96" height="96" fill="hsl(${hue} 45% 45%)"/><circle cx="48" cy="38" r="18" fill="hsl(${hue} 45% 75%)"/><rect x="18" y="62" width="60" height="34" rx="16" fill="hsl(${hue} 45% 75%)"/></svg>`;
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

function question(
  reviewId: string,
  payload: Omit<IdentityProposalPayload, 'proposalId'>,
  status: Review['status'] = 'pending'
): Review {
  return {
    reviewId,
    status,
    mode: 'single',
    purpose: 'identity.proposal',
    assignees: [],
    // Waiting since a few hours before the story renders, so the ages read "2h", "5h"...
    createdAt: new Date(Date.now() - (2 + reviewId.length) * 3_600_000).toISOString(),
    identityProposal: { proposalId: `p-${reviewId}`, ...payload },
  } as unknown as Review;
}

const SAME_VOICE = question('rev-voice', {
  proposalKind: 'voice.same_voice',
  subjects: [
    { role: 'a', entityId: 'ent-anchor', name: 'Example Anchor' },
    { role: 'b', clusterId: 'vs_7', hourAssetId: 'asset-morning' },
  ],
  score: 90,
  evidence: [
    { assetId: 'asset-morning', timeMs: 2_475_000, cropKey: 'crop-evidence', text: 'spk_2' },
    { assetId: 'asset-evening', timeMs: 724_000 },
  ],
  allowedDecisions: ['merge', 'keep_distinct', 'dismiss'],
});

const NAME_VARIANT = question('rev-name', {
  proposalKind: 'name.variant',
  subjects: [
    { role: 'a', entityId: 'ent-anchor', name: 'Example Anchor' },
    { role: 'b', entityId: 'ent-variant', name: 'E. Anchor' },
  ],
  evidence: [],
  context: { aAssetCount: 14, bAssetCount: 3 },
  allowedDecisions: ['merge', 'keep_distinct'],
});

const FACE_MATCH: Review = {
  ...question('rev-face', {
    proposalKind: 'face.match',
    subjects: [{ role: 'cluster', clusterId: 'fc_3', hourAssetId: 'asset-evening' }],
    score: 80,
    evidence: [{ assetId: 'asset-evening', timeMs: 61_000, cropKey: 'crop-face' }],
    allowedDecisions: ['bind_to', 'dismiss'],
  }),
  // Claimed by another reviewer: the row shows who holds it.
  status: 'in_progress',
  assignees: ['u-reviewer'],
};

const QUESTIONS = [SAME_VOICE, NAME_VARIANT, FACE_MATCH];

const NOW = '2026-01-01T00:00:00Z';

function person(id: string, name: string, extra: Record<string, unknown>) {
  return {
    id,
    entityTypeId: 'person',
    name,
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: NOW,
    createdBy: 'system',
    updatedAt: NOW,
    updatedBy: 'system',
    ...extra,
  };
}

function seed(client: QueryClient) {
  // The default tab, every open review (`status=pending,in_progress`).
  client.setQueryData(
    [
      ...identityKeys.list({
        type: 'identity',
        status: 'pending,in_progress',
        assignee: null,
        proposalGroup: null,
        proposalKind: null,
        q: null,
      }),
      'infinite',
    ],
    {
      pages: [{ data: { items: QUESTIONS, pagination: { hasMore: false } } }],
      pageParams: [undefined],
    }
  );
  // Each tab's counts (`meta.proposalGroups`).
  const counts = {
    mine: { voice: 1, face: 0, name: 1, evidence: 0 },
    unassigned: { voice: 1, face: 1, name: 0, evidence: 0 },
    open: { voice: 1, face: 1, name: 1, evidence: 0 },
    done: { voice: 4, face: 2, name: 1, evidence: 0 },
  };
  for (const [tab, value] of Object.entries(counts)) {
    client.setQueryData([...identityKeys.all, 'identity-tab-counts', tab], value);
  }
  // Who holds a claimed review.
  client.setQueryData(userDirectoryKey(), {
    users: [{ id: 'u-reviewer', displayName: 'Sam Lee', email: 'sam@example.com' }],
    teams: [],
  });
  // The type catalog: the person type's card columns decide the first facts, and the
  // type names label the linked records.
  client.setQueryData(entityKeys.custom('types'), [
    {
      id: 'person',
      displayName: 'Person',
      pluralDisplayName: 'People',
      icon: 'user',
      origin: 'system',
      sourceSchemaId: null,
      presentation: {
        titleField: 'name',
        listColumns: ['name', 'identityKind', 'verificationState', 'aliases', 'profile.jobTitle'],
      },
    },
    {
      id: 'organization',
      displayName: 'Organization',
      pluralDisplayName: 'Organizations',
      icon: 'building',
      origin: 'system',
      sourceSchemaId: null,
      presentation: null,
    },
  ]);

  client.setQueryData(
    entityKeys.detail('ent-anchor'),
    person('ent-anchor', 'Example Anchor', {
      aliases: ['E. Anchor', 'Ex Anchor'],
      thumbnail: tile(210),
      identityKind: 'human_person',
      verificationState: 'human_confirmed',
      assetCount: 14,
      metadata: {
        nationality: 'Example',
        profile: {
          jobTitle: 'News anchor',
          employer: 'Example News',
          languages: ['English', 'French'],
        },
      },
    })
  );
  client.setQueryData(
    entityKeys.detail('ent-variant'),
    person('ent-variant', 'E. Anchor', { assetCount: 3, metadata: { role: 'Reporter' } })
  );

  client.setQueryData(['entities', 'ent-anchor', 'rollups'], {
    entityId: 'ent-anchor',
    tenant: { assetCount: 14 },
    assets: [
      {
        entityId: 'ent-anchor',
        dimensionType: 'asset',
        dimensionId: 'asset-evening',
        totalScreenTimeMs: 5_400_000,
      },
      {
        entityId: 'ent-anchor',
        dimensionType: 'asset',
        dimensionId: 'asset-studio',
        totalScreenTimeMs: 2_400_000,
      },
      {
        entityId: 'ent-anchor',
        dimensionType: 'asset',
        dimensionId: 'asset-panel',
        totalScreenTimeMs: 600_000,
      },
    ],
  });
  client.setQueryData(['entities', 'ent-variant', 'rollups'], {
    entityId: 'ent-variant',
    assets: [
      {
        entityId: 'ent-variant',
        dimensionType: 'asset',
        dimensionId: 'asset-field',
        totalScreenTimeMs: 180_000,
      },
    ],
  });

  client.setQueryData(['entities', 'ent-anchor', 'faces'], {
    entityId: 'ent-anchor',
    faceCount: 12,
    homeIndexSlug: '',
    homeIndexDisplayName: '',
    items: ['crop-a', 'crop-b', 'crop-c'].map((cropKey, index) => ({
      faceId: `face-${index}`,
      cropKey,
      sourceAssetId: 'asset-evening',
    })),
  });
  client.setQueryData(['entities', 'ent-variant', 'faces'], {
    entityId: 'ent-variant',
    faceCount: 0,
    homeIndexSlug: '',
    homeIndexDisplayName: '',
    items: [],
  });

  client.setQueryData(
    ['entities', 'voices', 'person', 'ent-anchor'],
    [
      {
        globalSpeakerId: 'vs_1',
        number: 1,
        // One place this voice is heard: the card offers it as a clip. The turns lane is
        // not seeded, so the clip opens the asset at its start.
        appearances: [
          { hourAssetId: 'asset-studio', assignmentId: 'asg-1', hourSpeakerId: 'spk_0' },
        ],
      },
      { globalSpeakerId: 'vs_2', number: 2, appearances: [] },
      { globalSpeakerId: 'vs_3', number: 3, appearances: [] },
    ]
  );
  client.setQueryData(['entities', 'voices', 'person', 'ent-variant'], []);
  // The asset the voice clip names (`['assets', 'detail', id]`, the asset page's own key).
  client.setQueryData(['assets', 'detail', 'asset-studio'], {
    id: 'asset-studio',
    name: 'Studio Interview',
  });

  client.setQueryData(
    ['entities', 'ent-anchor', 'relationships'],
    [
      {
        relationshipId: 'rel-1',
        relationshipType: 'affiliated-with',
        sourceId: 'ent-anchor',
        targetId: 'ent-org',
        targetType: 'organization',
        targetDisplay: { name: 'Example News', status: 'active' },
      },
      {
        relationshipId: 'rel-3',
        relationshipType: 'interviewed',
        sourceId: 'ent-anchor',
        targetId: 'ent-guest',
        targetType: 'person',
        targetDisplay: { name: 'Example Guest', status: 'active' },
      },
      {
        relationshipId: 'rel-2',
        relationshipType: 'has-participant',
        sourceId: 'asset-evening',
        sourceType: 'asset',
        targetId: 'ent-anchor',
        sourceDisplay: { name: 'Evening News', status: 'active' },
      },
    ]
  );
  client.setQueryData(['entities', 'ent-variant', 'relationships'], []);

  for (const [assetId, title] of [
    ['asset-evening', 'Evening News'],
    ['asset-studio', 'Studio Interview'],
    ['asset-panel', 'Panel Talk'],
    ['asset-morning', 'Morning Show'],
    ['asset-field', 'Field Report'],
  ] as const) {
    client.setQueryData(assetTitleQueryKey(assetId), title);
  }

  for (const [key, hue] of [
    ['crop-a', 200],
    ['crop-b', 215],
    ['crop-c', 230],
    ['crop-evidence', 30],
    ['crop-face', 280],
  ] as const) {
    client.setQueryData(['media', 'sign-key', 'thumb', key], tile(hue));
  }
}

const StorySlot = createContext<ReactNode>(null);

function SlottedStory() {
  return <>{useContext(StorySlot)}</>;
}

const rootRoute = createRootRoute({ component: SlottedStory });

/** Router and a PRE-SEEDED query cache; nothing may fall through to a fetch. */
function WithAppContext({
  readEntities,
  children,
}: {
  /** Whether the reviewer may read entities; without it a person card shows the name only. */
  readEntities: boolean;
  children: ReactNode;
}) {
  const ability = useMemo(
    () =>
      createMongoAbility(
        readEntities
          ? [
              { action: 'read', subject: 'Review' },
              { action: 'read', subject: 'Entity' },
            ]
          : [{ action: 'read', subject: 'Review' }]
      ) as AppAbility,
    [readEntities]
  );
  const router = useMemo(
    () =>
      createRouter({
        routeTree: rootRoute,
        history: createMemoryHistory({ initialEntries: ['/'] }),
      }),
    []
  );
  const queryClient = useMemo(() => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    seed(client);
    return client;
  }, []);

  return (
    <StorySlot.Provider value={children}>
      <QueryClientProvider client={queryClient}>
        <AbilityContext.Provider value={ability}>
          {/* eslint-disable-next-line @typescript-eslint/no-explicit-any -- the memory
              router is not the app's registered router type, and typing it as such would
              require the generated route tree. */}
          <RouterProvider router={router as any} />
        </AbilityContext.Provider>
      </QueryClientProvider>
    </StorySlot.Provider>
  );
}

/** The screen with the picked question held in state, as the route holds it in `item`. */
function Screen({ initialItem }: { initialItem?: string }) {
  const [item, setItem] = useState<string | undefined>(initialItem);
  return <IdentityReviewScreen itemId={item} onItemChange={(id) => setItem(id ?? undefined)} />;
}

const meta: Meta<typeof IdentityReviewScreen> = {
  title: 'Review/IdentityReviewScreen',
  component: IdentityReviewScreen,
  parameters: { layout: 'fullscreen' },
  decorators: [
    (Story, { parameters }) => (
      <WithAppContext readEntities={parameters.readEntities !== false}>
        <div className="min-h-screen bg-background p-6">
          <Story />
        </div>
      </WithAppContext>
    ),
  ],
};

export default meta;

/** A person beside an unnamed voice cluster: the common question. */
export const PersonAndCluster: StoryObj = {
  render: () => <Screen />,
};

/** Two people who may be one: the merge asks which person to keep. */
export const TwoPeople: StoryObj = {
  render: () => <Screen initialItem="rev-name" />,
};

/** One face cluster with nobody bound: the decision asks for a person. */
export const ClusterOnly: StoryObj = {
  render: () => <Screen initialItem="rev-face" />,
};

/** A reviewer who may not read entities: the person card shows the name and says why. */
export const WithoutEntityAccess: StoryObj = {
  parameters: { readEntities: false },
  render: () => <Screen />,
};

const GROUPED_KEY = 'medialake.review.identity.groupByPerson';

/** "By person" on: the reviews filed under the people they name, unnamed ones last. */
export const GroupedByPerson: StoryObj = {
  beforeEach: () => {
    window.localStorage.setItem(GROUPED_KEY, '1');
    return () => window.localStorage.removeItem(GROUPED_KEY);
  },
  render: () => <Screen />,
};
