/**
 * The knowledge-base switch: the one semantic lane this form can author.
 *
 * A provider channel needs only the provider's id — no route, no encoder, no index —
 * so it is a switch rather than a channel editor. Two things are load-bearing:
 *
 * - it is OFFERED only while the tenant has a queryable provider (or the profile
 *   already has the channel), because a channel over a provisioning provider would
 *   publish as a user-visible "results are partial" degradation on every search;
 * - the saved payload carries exactly one provider channel when on and none when
 *   off, with every other channel passed through untouched.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { SearchProvider } from '@/features/settings/search-providers/types';

import { PROVIDER_CHANNEL_ID, withProviderChannel } from '../model';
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
vi.mock('../api', () => ({
  useAuthoringVectorIndexes: () => ({ data: { items: [] }, isLoading: false }),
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
});

describe('withProviderChannel (pure)', () => {
  it('adds exactly one canonical provider channel when enabled', () => {
    const out = withProviderChannel([LEXICAL], { enabled: true, providerId: 'sp-1' });
    expect(out).toHaveLength(2);
    expect(out[1]).toMatchObject({
      channelId: PROVIDER_CHANNEL_ID,
      projection: 'asset',
      kind: 'provider',
      providerId: 'sp-1',
      keywordFields: [],
    });
  });

  it('keeps an existing provider channel but re-points it at the current provider', () => {
    const edited = { ...PROVIDER_CHANNEL, retrieveDepth: 7, modalities: ['video'] };
    const out = withProviderChannel([LEXICAL, edited], { enabled: true, providerId: 'sp-new' });
    const provider = out.filter((c) => c.kind === 'provider');
    expect(provider).toHaveLength(1);
    expect(provider[0]).toMatchObject({
      providerId: 'sp-new',
      retrieveDepth: 7,
      modalities: ['video'],
    });
  });

  it('removes every provider channel when disabled and touches nothing else', () => {
    expect(
      withProviderChannel([LEXICAL, PROVIDER_CHANNEL], { enabled: false, providerId: 'sp-1' })
    ).toEqual([LEXICAL]);
  });

  it('cannot add a channel with no provider to point at', () => {
    expect(withProviderChannel([LEXICAL], { enabled: true, providerId: null })).toEqual([LEXICAL]);
  });
});

describe('the switch is offered only when it can do something', () => {
  it('is absent when the tenant has no queryable provider and the profile has no channel', () => {
    render(<ProfileEditorDialog isOpen onClose={() => {}} profile={profile([LEXICAL])} />);
    expect(screen.queryByTestId('profile-editor-use-knowledge-base')).toBeNull();
  });

  it('is absent when the only provider is still syncing for the first time', () => {
    providers = [{ ...readyProvider(), status: 'initial_sync', queryable: false }];
    render(<ProfileEditorDialog isOpen onClose={() => {}} profile={profile([LEXICAL])} />);
    expect(screen.queryByTestId('profile-editor-use-knowledge-base')).toBeNull();
  });

  it('is offered, off, when the tenant has a ready provider', () => {
    providers = [readyProvider()];
    render(<ProfileEditorDialog isOpen onClose={() => {}} profile={profile([LEXICAL])} />);
    expect(kbSwitchInput()).not.toBeChecked();
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_KEYWORD');
  });

  it('is offered, on, when the profile already has the channel even without a queryable provider', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([LEXICAL, PROVIDER_CHANNEL])}
      />
    );
    expect(kbSwitchInput()).toBeChecked();
    expect(
      screen.getByText('SEARCH_PROFILES.EDITOR.USE_KNOWLEDGE_BASE_UNAVAILABLE')
    ).toBeInTheDocument();
  });
});

describe('the saved payload', () => {
  it('turning it on adds the channel and the derived mode becomes hybrid', async () => {
    providers = [readyProvider()];
    render(<ProfileEditorDialog isOpen onClose={() => {}} profile={profile([LEXICAL])} />);
    await userEvent.click(kbSwitchInput());
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_HYBRID');
    await userEvent.click(screen.getByTestId('profile-editor-save'));
    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    const provider = payload.channels?.filter((c) => c.kind === 'provider') ?? [];
    expect(provider).toHaveLength(1);
    expect(provider[0]).toMatchObject({ channelId: PROVIDER_CHANNEL_ID, providerId: 'sp-1' });
    expect(payload.channels?.some((c) => c.kind === 'lexical')).toBe(true);
  });

  it('turning it off removes the channel and the mode drops back to keyword', async () => {
    providers = [readyProvider()];
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([LEXICAL, PROVIDER_CHANNEL])}
      />
    );
    await userEvent.click(kbSwitchInput());
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent('MODE_KEYWORD');
    await userEvent.click(screen.getByTestId('profile-editor-save'));
    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.channels?.some((c) => c.kind === 'provider')).toBe(false);
  });

  it('an untouched save re-points an existing channel at the tenant’s current provider', async () => {
    providers = [readyProvider('sp-current')];
    render(
      <ProfileEditorDialog
        isOpen
        onClose={() => {}}
        profile={profile([LEXICAL, PROVIDER_CHANNEL])}
      />
    );
    await userEvent.click(screen.getByTestId('profile-editor-save'));
    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.channels?.find((c) => c.kind === 'provider')).toMatchObject({
      providerId: 'sp-current',
    });
  });
});
