/**
 * Embedding indexes beside the knowledge base: every semantic lane in one profile.
 *
 * The profile editor authors three kinds of semantic lane and they must coexist:
 *
 * - a Marengo 3.0 index lane, whose query is embedded on Bedrock (`modelProviderId`
 *   null, the pre-provider default);
 * - a Marengo 3.5 index lane, whose query is embedded through TwelveLabs
 *   (`modelProviderId: 'twelvelabs'`) — a different space from 3.0 at the same 512-d;
 * - the tenant's knowledge-base lane.
 *
 * Load-bearing: the endpoint REPLACES the profile, so a save must carry every lane the
 * author did not remove, each with the query model its index declared.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { SearchProvider } from '@/features/settings/search-providers/types';

import type { AuthoringVectorIndex } from '../api';
import { PROVIDER_CHANNEL_ID, vectorChannelFromIndex } from '../model';
import type { CreateSearchProfileInput, SearchProfile } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

let providers: SearchProvider[] = [];
vi.mock('@/features/settings/search-providers/api', () => ({
  useSearchProviders: () => ({
    data: { providers, availability: null, maxProvidersPerTenant: 1 },
  }),
}));

const updateMutate = vi.fn();
const createMutate = vi.fn();
let indexes: AuthoringVectorIndex[] = [];
vi.mock('../api', () => ({
  useAuthoringVectorIndexes: () => ({ data: { items: indexes }, isLoading: false }),
  useBindableFields: () => ({ data: { fields: [] } }),
  useCreateSearchProfile: () => ({ mutateAsync: createMutate, isPending: false }),
  useUpdateSearchProfile: () => ({ mutateAsync: updateMutate, isPending: false }),
}));

import { ProfileEditorDialog } from '../components/ProfileEditorDialog';

const LEXICAL = {
  channelId: 'asset',
  projection: 'asset',
  kind: 'lexical' as const,
  keywordFields: [{ fieldId: 'fld-a-title', boost: 3, highlight: true, required: true }],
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
};

const PROVIDER_CHANNEL = {
  ...LEXICAL,
  channelId: PROVIDER_CHANNEL_ID,
  kind: 'provider' as const,
  keywordFields: [],
  retrieveDepth: 50,
  providerId: 'sp-old',
};

function readyProvider(id = 'sp-1'): SearchProvider {
  return {
    providerId: id,
    kind: 'bedrock_managed_kb',
    name: 'Marengo KB',
    description: '',
    region: 'us-east-1',
    status: 'ready',
    queryable: true,
    lastError: null,
    settings: {
      audioSegmentation: { method: 'dynamic', durationSec: 4 },
      videoSegmentation: { method: 'dynamic', durationSec: 4 },
      includeImages: true,
      rerank: 'none',
      retrieveDepth: 50,
    },
    resources: {
      knowledgeBaseId: 'KB1',
      knowledgeBaseArn: null,
      knowledgeBaseStatus: 'ACTIVE',
      dataSourceId: 'DS1',
    },
    sync: {
      lastJobId: null,
      lastJobStatus: 'COMPLETE',
      startedAt: null,
      completedAt: null,
      documentsIndexed: 1,
      documentsFailed: 0,
      inProgress: false,
    },
    createdBy: 'u-1',
    createdAt: '2026-09-17T00:00:00Z',
    updatedAt: '2026-09-17T00:00:00Z',
    revision: 1,
  };
}

const MARENGO_30: AuthoringVectorIndex = {
  slug: 'video-visual-segment',
  name: 'Video visual (segment)',
  modality: 'video',
  representation: 'visual',
  embeddingSpace: 'marengo-3.0',
  expectedModels: [{ modelId: 'twelvelabs.marengo-embed-3-0-v1:0', providerId: 'bedrock' }],
  geometry: { dimension: 512 },
  status: 'active',
};

const MARENGO_35: AuthoringVectorIndex = {
  slug: 'video-visual-segment-m35',
  name: 'Video visual (segment, Marengo 3.5)',
  modality: 'video',
  representation: 'visual',
  embeddingSpace: 'marengo-3.5',
  expectedModels: [{ modelId: 'marengo3.5', providerId: 'twelvelabs' }],
  geometry: { dimension: 512 },
  status: 'active',
};

const M30_LANE = vectorChannelFromIndex(MARENGO_30) as SearchProfile['channels'][number];
const M35_LANE = vectorChannelFromIndex(MARENGO_35) as SearchProfile['channels'][number];

async function save(): Promise<CreateSearchProfileInput> {
  await userEvent.click(screen.getByTestId('profile-editor-save'));
  return updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
}

function profile(channels: SearchProfile['channels']): SearchProfile {
  const hasSemantic = channels.some((c) => c.kind !== 'lexical');
  return {
    tenantId: 't-1',
    createdAt: '2026-08-01T00:00:00Z',
    updatedAt: '2026-08-01T00:00:00Z',
    profileId: 'sp-1',
    revision: 2,
    status: 'published',
    display: { name: 'Editorial', description: '', icon: null, allowUserSelection: true },
    availability: { selectionPermission: null, allowUserDefault: true },
    targets: ['assets'],
    momentMerge: { enabled: true, maxSpanSeconds: 30 },
    retrievalPolicy: {
      searchMode: hasSemantic ? 'hybrid' : 'keyword',
      showSemanticToggle: false,
      keyword: {
        syntax: {
          implicitOperator: 'and',
          commaOperator: 'or',
          allowQuotedPhrases: true,
          allowExplicitOperators: false,
          allowedExplicitOperators: [],
          allowNegation: false,
          allowParentheses: false,
          minimumShouldMatch: null,
          maxTerms: 20,
          maxOrGroups: 4,
        },
        fieldBindings: [{ fieldId: 'fld-a-title', boost: 3, highlight: true, required: true }],
      },
    },
    channels,
    facets: [],
    sorts: [],
    inlineCommands: [],
    rankingRules: [],
    suggestFieldIds: [],
  } as unknown as SearchProfile;
}

const kbSwitchInput = () =>
  screen
    .getByTestId('profile-editor-use-knowledge-base')
    .querySelector('input[type="checkbox"]') as HTMLInputElement;

beforeEach(() => {
  updateMutate.mockReset().mockResolvedValue({});
  createMutate.mockReset().mockResolvedValue({});
  providers = [];
  indexes = [MARENGO_30, MARENGO_35];
});

describe('index lanes and the knowledge base together', () => {
  it('keeps all three semantic lanes on an untouched save, each with its own query model', async () => {
    providers = [readyProvider()];
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([
          LEXICAL,
          M30_LANE,
          M35_LANE,
          { ...PROVIDER_CHANNEL, providerId: 'sp-1' },
        ])}
      />
    );
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_HYBRID');
    expect(screen.queryByTestId('profile-editor-mode-warning')).not.toBeInTheDocument();

    const payload = await save();
    const vector = payload.channels?.filter((c) => c.kind === 'vector') ?? [];
    expect(vector.map((c) => c.routeAlias)).toEqual([
      'video-visual-segment',
      'video-visual-segment-m35',
    ]);
    expect(vector[0]).toMatchObject({
      modelId: 'twelvelabs.marengo-embed-3-0-v1:0',
      dimensions: 512,
    });
    expect(vector[1]).toMatchObject({
      modelId: 'marengo3.5',
      modelProviderId: 'twelvelabs',
      dimensions: 512,
    });
    expect(payload.channels?.filter((c) => c.kind === 'provider')).toHaveLength(1);
    expect(payload.channels?.some((c) => c.kind === 'lexical')).toBe(true);
  });

  it('warns that the 3.0 and 3.5 lanes are different embedding spaces', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([LEXICAL, M30_LANE, M35_LANE])}
      />
    );
    expect(screen.getByTestId('profile-editor-semantic-mixed-warning')).toBeInTheDocument();
  });

  it('removing the Marengo 3.5 lane keeps the Marengo 3.0 lane and the knowledge base', async () => {
    providers = [readyProvider()];
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([
          LEXICAL,
          M30_LANE,
          M35_LANE,
          { ...PROVIDER_CHANNEL, providerId: 'sp-1' },
        ])}
      />
    );
    await userEvent.click(
      screen.getByTestId('profile-editor-semantic-remove-video-visual-segment-m35')
    );
    const payload = await save();
    expect(payload.channels?.filter((c) => c.kind === 'vector').map((c) => c.routeAlias)).toEqual([
      'video-visual-segment',
    ]);
    expect(payload.channels?.some((c) => c.kind === 'provider')).toBe(true);
  });

  it('switching the knowledge base off leaves an index lane, so the mode stays hybrid', async () => {
    providers = [readyProvider()];
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([LEXICAL, M35_LANE, { ...PROVIDER_CHANNEL, providerId: 'sp-1' }])}
      />
    );
    await userEvent.click(kbSwitchInput());
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_HYBRID');
    const payload = await save();
    expect(payload.channels?.some((c) => c.kind === 'provider')).toBe(false);
    expect(payload.channels?.find((c) => c.kind === 'vector')).toMatchObject({
      routeAlias: 'video-visual-segment-m35',
      modelProviderId: 'twelvelabs',
    });
  });

  it('removing the last index lane with the knowledge base off drops back to keyword', async () => {
    render(
      <ProfileEditorDialog isOpen onClose={() => {}} profile={profile([LEXICAL, M35_LANE])} />
    );
    await userEvent.click(
      screen.getByTestId('profile-editor-semantic-remove-video-visual-segment-m35')
    );
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_KEYWORD');
    const payload = await save();
    expect(payload.channels?.some((c) => c.kind !== 'lexical')).toBe(false);
  });
});
