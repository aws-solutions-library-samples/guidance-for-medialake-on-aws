/**
 * Search Profiles — the admin surface, rendered in a real browser.
 *
 * This exists because a layout change in this repo once passed its class-name
 * assertions and did nothing visible. The unit tests next door cover behaviour
 * (which modes offer the Semantic switch, what the save payload carries); this file
 * covers what the screen LOOKS like, at a viewport, without a login.
 *
 * No network and no MSW: every hook here reads through TanStack Query, so the story
 * seeds the query cache under the exact keys the hooks use. A seeded cache is a
 * truthful stand-in — the components take the same code path they take against the
 * API — and it keeps the story runnable with no session, which is the point.
 *
 * The three profiles are the three states the screen exists to distinguish: one
 * healthy, one degraded and naming what it dropped, one blocked. A story with only
 * healthy rows would hide the styling that carries the actual meaning.
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { createMongoAbility } from '@casl/ability';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';

import { AbilityContext } from '@/authorization/ability';
import type { AppAbility } from '@/authorization/types';

import { ProfileEditorDialog } from './ProfileEditorDialog';
import { SearchProfilesPanel } from './SearchProfilesPanel';
import { searchProfileKeys } from '../api';
import type {
  BindableField,
  BindableFieldCatalog,
  ProfileDependencies,
  SearchMode,
  SearchProfile,
} from '../types';

function field(
  fieldId: string,
  displayName: string,
  physical: string,
  opts: { bound?: boolean; sort?: boolean; facet?: boolean } = {}
): BindableField {
  const bound = opts.bound ?? true;
  return {
    fieldId,
    displayName,
    // Null when unbound: only a projection that activated the field can own it, which is
    // exactly the case the editor must not write a binding for.
    projection: bound ? 'asset' : null,
    mappingType: 'text',
    sortMappingType: 'keyword',
    sourcePath: `payload.${displayName.toLowerCase()}`,
    operations: ['keyword'],
    physicalFields: {
      keyword: physical,
      facet: `${physical}.keyword`,
      sort: `${physical}.keyword`,
    },
    fieldType: 'string',
    schemaId: 'asset-core',
    bound,
    declaredBySchema: true,
    keywordEligible: bound,
    facetEligible: bound && (opts.facet ?? true),
    sortable: bound && (opts.sort ?? true),
    suggestEligible: bound,
    filterEligible: bound,
    declaredCeiling: {
      keyword: true,
      facet: opts.facet ?? true,
      sort: opts.sort ?? true,
      suggest: true,
      filter: true,
    },
  };
}

const CATALOG: BindableFieldCatalog = {
  projections: [
    { projectionId: 'asset', revision: 7, manifestHash: 'sha256:9f2c…' },
    { projectionId: 'segment', revision: 3, manifestHash: 'sha256:41ab…' },
  ],
  schemaAvailable: true,
  fields: [
    field('fld-a-title', 'Title', 'title'),
    field('fld-a-description', 'Description', 'description', { sort: false }),
    field('fld-a-tags', 'Tags', 'tags'),
    field('fld-a-type', 'Asset Type', 'asset_type'),
    field('fld-a-status', 'Status', 'status'),
    field('fld-a-created', 'Created', 'created_at'),
    field('fld-a-transcript', 'Transcript', 'transcript'),
    // Declared by Schema but not activated in this revision — renders disabled and
    // says why, which is the case the picker is careful about.
    field('fld-a-exif-lens', 'Lens', 'technical.lens', { bound: false }),
    field('fld-a-rights', 'Rights Territory', 'rights.territory', { bound: false }),
  ],
};

/**
 * The keyword bindings, declared once.
 *
 * The API emits these twice by design — on the owning channel (authoritative) and
 * flattened onto `retrievalPolicy.keyword.fieldBindings` (derived, read-only) — so the
 * fixture shares one list rather than letting the two copies drift.
 */
const KEYWORD_BINDINGS = [
  { fieldId: 'fld-a-title', boost: 3, highlight: true, required: true },
  { fieldId: 'fld-a-description', boost: 1, highlight: true, required: false },
  { fieldId: 'fld-a-tags', boost: 1, highlight: false, required: false },
  { fieldId: 'fld-a-transcript', boost: 1, highlight: true, required: false },
];

function profile(
  overrides: Partial<SearchProfile> & {
    profileId: string;
    name: string;
    searchMode: SearchMode;
  }
): SearchProfile {
  const { name, searchMode, profileId, ...rest } = overrides;
  return {
    tenantId: 'default',
    createdAt: '2026-07-02T09:15:00Z',
    updatedAt: '2026-08-11T17:42:00Z',
    profileId,
    revision: 4,
    status: 'published',
    display: {
      name,
      description: '',
      icon: null,
      allowUserSelection: true,
    },
    availability: { selectionPermission: null, allowUserDefault: true },
    targets: ['assets'],
    momentMerge: { enabled: true, maxSpanSeconds: 30 },
    retrievalPolicy: {
      searchMode,
      retrievalMode: 'channels',
      semanticDefault: false,
      showSemanticToggle: false,
      keyword: {
        syntax: {
          implicitOperator: 'and',
          commaOperator: 'or',
          allowQuotedPhrases: true,
          allowExplicitOperators: true,
          allowedExplicitOperators: ['AND', 'OR'],
          allowNegation: true,
          allowParentheses: true,
          minimumShouldMatch: null,
          maxTerms: 20,
          maxOrGroups: 4,
        },
        fieldBindings: KEYWORD_BINDINGS,
      },
    },
    // The authority for the bindings the flattened view above reports. A story that
    // carried only the flat list described a response the API cannot produce, which is
    // how the panel shipped reading a key that was never there.
    channels: [
      {
        channelId: 'asset',
        projection: 'asset',
        kind: 'lexical',
        keywordFields: KEYWORD_BINDINGS,
        namespaces: [],
        retrieveDepth: 100,
        routeAlias: null,
        indexId: null,
        embeddingSetId: null,
        modelId: null,
        modelVersion: null,
        dimensions: null,
        modalities: [],
        representationIds: [],
      },
    ],
    facets: [
      { fieldId: 'fld-a-type', control: 'multiselect', required: false },
      { fieldId: 'fld-a-status', control: 'multiselect', required: false },
      { fieldId: 'fld-a-created', control: 'range', required: false },
    ],
    sorts: [
      { fieldId: 'fld-a-created', defaultOrder: 'desc', required: false },
      { fieldId: 'fld-a-title', defaultOrder: 'asc', required: false },
    ],
    inlineCommands: [],
    rankingRules: [],
    suggestFieldIds: [],
    degradations: [],
    isTenantDefault: false,
    ...rest,
  };
}

const EDITORIAL = profile({
  profileId: 'sp-editorial',
  name: 'Editorial Discovery',
  searchMode: 'keyword',
  display: {
    name: 'Editorial Discovery',
    description: 'What the newsroom sees: titles and transcripts, filtered by type and status.',
    icon: 'film',
    allowUserSelection: true,
  },
  isTenantDefault: true,
});

const SEMANTIC_PREVIEW = profile({
  profileId: 'sp-semantic-preview',
  name: 'Semantic Preview',
  searchMode: 'hybrid',
  status: 'published_degraded',
  display: {
    name: 'Semantic Preview',
    description: 'Hybrid retrieval for the research team, ahead of the vector plane.',
    icon: null,
    allowUserSelection: true,
  },
  degradations: [
    {
      kind: 'strategyUnavailable',
      fieldId: null,
      feature: 'retrieval',
      reason: 'semanticHalfUnavailable',
      detail: 'Semantic retrieval is not active; the keyword half of this profile still runs.',
      userVisible: true,
    },
    {
      kind: 'fieldNotProvisioned',
      fieldId: 'fld-a-exif-lens',
      feature: 'facet',
      reason: 'projectionBindingMissing',
      detail: 'Lens is declared by Schema but not bound in content-search revision 7.',
      userVisible: false,
    },
  ],
});

const VECTOR_ONLY = profile({
  profileId: 'sp-vector-only',
  name: 'Vector Only',
  searchMode: 'embedding',
  status: 'blocked',
  display: {
    name: 'Vector Only',
    description: 'Semantic-only retrieval. Cannot serve queries until a vector index exists.',
    icon: null,
    allowUserSelection: false,
  },
  degradations: [
    {
      kind: 'strategyUnavailable',
      fieldId: null,
      feature: 'retrieval',
      reason: 'embeddingRetrievalUnavailable',
      detail: 'No subset of semantic-only retrieval can run, so the profile is not selectable.',
      userVisible: true,
    },
  ],
});

const DEPENDENCIES: ProfileDependencies = {
  profileId: 'sp-editorial',
  projections: [
    { projectionId: 'asset', revision: 7, manifestHash: 'sha256:9f2c…' },
    { projectionId: 'segment', revision: 3, manifestHash: 'sha256:41ab…' },
  ],
  fields: [
    {
      fieldId: 'fld-a-title',
      displayName: 'Title',
      feature: 'keyword',
      bound: true,
      physicalField: 'title',
      mappingType: 'text',
    },
    {
      fieldId: 'fld-a-transcript',
      displayName: 'Transcript',
      feature: 'keyword',
      bound: true,
      physicalField: 'transcript',
      mappingType: 'text',
    },
    {
      fieldId: 'fld-a-type',
      displayName: 'Asset Type',
      feature: 'facet',
      bound: true,
      physicalField: 'asset_type.keyword',
      mappingType: 'keyword',
    },
    {
      fieldId: 'fld-a-exif-lens',
      displayName: 'Lens',
      feature: 'facet',
      bound: false,
      physicalField: null,
      mappingType: null,
    },
    {
      fieldId: 'fld-a-created',
      displayName: 'Created',
      feature: 'sort',
      bound: true,
      physicalField: 'created_at',
      mappingType: 'date',
    },
  ],
  unboundCount: 1,
};

const StorySlot = createContext<ReactNode>(null);

function SlottedStory() {
  return <>{useContext(StorySlot)}</>;
}

const rootRoute = createRootRoute({ component: SlottedStory });

/**
 * Router, ability and a PRE-SEEDED query cache.
 *
 * The ability grants exactly `configure Tenant`, which is what `RequirePermission`
 * gates this panel on — granting everything would hide a wiring mistake there.
 */
function WithAppContext({ children }: { children: ReactNode }) {
  const router = useMemo(
    () =>
      createRouter({
        routeTree: rootRoute,
        history: createMemoryHistory({ initialEntries: ['/'] }),
      }),
    []
  );

  const ability = useMemo(
    () => createMongoAbility([{ action: 'configure', subject: 'Tenant' }]) as AppAbility,
    []
  );

  const queryClient = useMemo(() => {
    const client = new QueryClient({
      // Nothing may fall through to a fetch: an unseeded key must render its empty
      // state immediately rather than retry against an API that is not there.
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(searchProfileKeys.list({}), [EDITORIAL, SEMANTIC_PREVIEW, VECTOR_ONLY]);
    client.setQueryData(['search-profiles', 'default'], { profileId: EDITORIAL.profileId });
    client.setQueryData(['search-profiles', 'bindable-fields'], CATALOG);
    for (const id of [EDITORIAL.profileId, SEMANTIC_PREVIEW.profileId, VECTOR_ONLY.profileId]) {
      client.setQueryData([...searchProfileKeys.detail(id), 'dependencies'], {
        ...DEPENDENCIES,
        profileId: id,
      });
    }
    return client;
  }, []);

  return (
    <StorySlot.Provider value={children}>
      <QueryClientProvider client={queryClient}>
        <AbilityContext.Provider value={ability}>
          {/* eslint-disable-next-line @typescript-eslint/no-explicit-any -- the memory
              router is not the app's registered router type, and typing it as such
              would require the generated route tree. */}
          <RouterProvider router={router as any} />
        </AbilityContext.Provider>
      </QueryClientProvider>
    </StorySlot.Provider>
  );
}

const meta: Meta<typeof SearchProfilesPanel> = {
  title: 'Settings/SearchProfiles',
  component: SearchProfilesPanel,
  parameters: { layout: 'fullscreen' },
  decorators: [
    (Story) => (
      <WithAppContext>
        <div className="min-h-screen bg-background p-6">
          <div className="mx-auto max-w-5xl">
            <Story />
          </div>
        </div>
      </WithAppContext>
    ),
  ],
};

export default meta;

/** The list: one healthy profile, one degraded, one blocked. */
export const Panel: StoryObj<typeof SearchProfilesPanel> = {
  render: () => <SearchProfilesPanel />,
};

/** The editor on a keyword profile — the Semantic switch must be absent here. */
export const EditorKeyword: StoryObj = {
  render: () => <ProfileEditorDialog isOpen onClose={() => undefined} profile={EDITORIAL} />,
};

/** The editor on a hybrid profile — the switch appears, under the degraded warning. */
export const EditorHybrid: StoryObj = {
  render: () => (
    <ProfileEditorDialog
      isOpen
      onClose={() => undefined}
      profile={{
        ...SEMANTIC_PREVIEW,
        retrievalPolicy: { ...SEMANTIC_PREVIEW.retrievalPolicy, showSemanticToggle: true },
      }}
    />
  ),
};

/** The editor on a semantic-only profile — blocked at publish, and it says so. */
export const EditorEmbedding: StoryObj = {
  render: () => <ProfileEditorDialog isOpen onClose={() => undefined} profile={VECTOR_ONLY} />,
};
