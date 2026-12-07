/**
 * The provider-only switch: ranking from the knowledge base alone.
 *
 * Three things are load-bearing, and each fails silently rather than loudly:
 *
 * - the switch is offered ONLY while the knowledge base is on, because ranking from a
 *   provider a profile does not have retrieves nothing at all;
 * - the saved payload carries `retrievalMode: 'provider'` — omit it and the backend keeps
 *   fusing every lane while the form claims otherwise;
 * - switching the knowledge base OFF forces the mode back, so a profile cannot be left
 *   claiming provider retrieval with no provider channel to serve it.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { SearchProvider } from '@/features/settings/search-providers/types';

import { PROVIDER_CHANNEL_ID } from '../model';
import type { SearchProfile } from '../types';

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
  // Non-empty: the form refuses to save a profile with no keyword field, so an empty
  // list here would fail every payload assertion for a reason unrelated to the mode.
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
  providerId: 'sp-1',
};

function readyProvider(): SearchProvider {
  return {
    providerId: 'sp-1',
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

function profile(
  channels: SearchProfile['channels'],
  retrievalMode: 'channels' | 'provider' = 'channels'
): SearchProfile {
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
      searchMode: channels.some((c) => c.kind !== 'lexical') ? 'hybrid' : 'keyword',
      retrievalMode,
      semanticDefault: false,
      showSemanticToggle: false,
      keyword: {
        syntax: {
          implicitOperator: 'and',
          commaOperator: 'or',
          allowQuotedPhrases: true,
          allowExplicitOperators: true,
          allowedExplicitOperators: ['and', 'or'],
          allowNegation: false,
          allowParentheses: false,
          minimumShouldMatch: null,
          maxTerms: 20,
          maxOrGroups: 8,
        },
        fieldBindings: [],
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

const kbSwitch = () =>
  screen
    .getByTestId('profile-editor-use-knowledge-base')
    .querySelector('input[type="checkbox"]') as HTMLInputElement;

const providerOnlySwitch = () =>
  screen
    .getByTestId('profile-editor-provider-only')
    .querySelector('input[type="checkbox"]') as HTMLInputElement;

beforeEach(() => {
  updateMutate.mockReset().mockResolvedValue({});
  createMutate.mockReset().mockResolvedValue({});
  providers = [readyProvider()];
});

async function save() {
  await userEvent.click(screen.getByTestId('profile-editor-save'));
}

describe('the provider-only switch is offered only when it can do something', () => {
  it('is absent while the knowledge base is off', () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);

    expect(kbSwitch().checked).toBe(false);
    expect(screen.queryByTestId('profile-editor-provider-only')).toBeNull();
  });

  it('appears once the knowledge base is switched on', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);

    await userEvent.click(kbSwitch());

    expect(screen.getByTestId('profile-editor-provider-only')).toBeTruthy();
    // Off by default: turning the knowledge base on must not silently stop the other
    // lanes from contributing.
    expect(providerOnlySwitch().checked).toBe(false);
  });

  it('reflects a profile already stored as provider-only', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'provider')}
      />
    );

    expect(providerOnlySwitch().checked).toBe(true);
  });

  it('warns that exact title matching stops ranking results', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'provider')}
      />
    );

    expect(screen.getByTestId('profile-editor-provider-only-warning')).toBeTruthy();
  });
});

describe('the saved payload records the mode', () => {
  it('sends provider after switching the knowledge base and the mode on', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);

    await userEvent.click(kbSwitch());
    await userEvent.click(providerOnlySwitch());
    await save();

    expect(updateMutate).toHaveBeenCalled();
    const payload = updateMutate.mock.calls[0][0];
    expect(payload.data.retrievalPolicy.retrievalMode).toBe('provider');
    // The provider channel has to travel with the mode: one without the other is the
    // configuration that ranks from nothing.
    expect(payload.data.channels.some((c: { kind: string }) => c.kind === 'provider')).toBe(true);
  });

  it('sends channels after switching the mode back off', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'provider')}
      />
    );

    await userEvent.click(providerOnlySwitch());
    await save();

    const payload = updateMutate.mock.calls[0][0];
    expect(payload.data.retrievalPolicy.retrievalMode).toBe('channels');
    // The knowledge base stays on — only the exclusivity was withdrawn.
    expect(payload.data.channels.some((c: { kind: string }) => c.kind === 'provider')).toBe(true);
  });

  it('forces the mode back when the knowledge base is switched off', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'provider')}
      />
    );

    await userEvent.click(kbSwitch());
    await save();

    const payload = updateMutate.mock.calls[0][0];
    // A profile with no provider channel that still claimed provider retrieval would rank
    // from nothing, which reads as a broken search rather than a chosen configuration.
    expect(payload.data.retrievalPolicy.retrievalMode).toBe('channels');
    expect(payload.data.channels.some((c: { kind: string }) => c.kind === 'provider')).toBe(false);
  });
});

describe('the semantic default is independent of whether the switch is shown', () => {
  const semanticDefaultInput = () =>
    screen
      .getByTestId('profile-editor-semantic-default')
      .querySelector('input[type="checkbox"]') as HTMLInputElement;

  it('is offered for a semantic profile that hides the toggle', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'channels')}
      />
    );

    // Hidden-and-always-on is the configuration the old model could not express, so the
    // control must not be gated on the visibility switch.
    expect(semanticDefaultInput()).toBeTruthy();
  });

  it('sends the default on save', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'channels')}
      />
    );

    await userEvent.click(semanticDefaultInput());
    await save();

    expect(updateMutate.mock.calls[0][0].data.retrievalPolicy.semanticDefault).toBe(true);
  });

  it('forces the default on for a provider-only profile and explains why', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profile([LEXICAL, PROVIDER_CHANNEL], 'provider')}
      />
    );

    // No control to set: the provider IS the retrieval, so semantic cannot be switched off.
    expect(screen.queryByTestId('profile-editor-semantic-default')).toBeNull();
    expect(screen.getByTestId('profile-editor-semantic-forced')).toBeTruthy();

    await userEvent.click(providerOnlySwitch());
    await userEvent.click(providerOnlySwitch());
    await save();

    expect(updateMutate.mock.calls[0][0].data.retrievalPolicy.semanticDefault).toBe(true);
  });
});

describe('the Entities section (scope policy)', () => {
  const entitiesSwitch = () =>
    screen
      .getByTestId('profile-editor-entities-enabled')
      .querySelector('input[type="checkbox"]') as HTMLInputElement;

  it('is present, and off by default for a profile with no entities block', () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);

    expect(entitiesSwitch().checked).toBe(false);
    // The scope and filter controls only appear once entities are on.
    expect(screen.queryByTestId('profile-editor-default-scope')).toBeNull();
  });

  it('switching entities on adds the channel, the target and the block to the payload', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);

    await userEvent.click(entitiesSwitch());
    expect(screen.getByTestId('profile-editor-default-scope')).toBeTruthy();
    await save();

    const data = updateMutate.mock.calls[0][0].data;
    // Scope travels as its own block; the retired lens keys never do —
    // the server refuses them by name.
    expect(data.scope).toEqual({ defaultScope: 'all', userSelectable: true });
    expect(data.entities).toEqual({
      scopeTypes: [],
      assetCombination: 'and',
      linkDepth: 'related',
    });
    expect(data.targets).toContain('entities');
    const entityChannel = data.channels.find(
      (c: { channelId: string }) => c.channelId === 'entity'
    );
    expect(entityChannel).toMatchObject({ kind: 'lexical', projection: 'entity' });
    // A new entity channel ORs its words, like the seeded one.
    expect(entityChannel.syntax).toEqual({ implicitOperator: 'or' });
    expect(entityChannel.keywordFields.map((f: { fieldId: string }) => f.fieldId)).toEqual([
      'entity.name',
      'entity.aliases',
    ]);
  });

  it('switching narrowing off writes assetCombination none; the depth pick writes linkDepth', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile([LEXICAL])} />);
    await userEvent.click(entitiesSwitch());
    // Depth is offered while the selection narrows media.
    expect(screen.getByTestId('profile-editor-entity-link-depth')).toBeTruthy();
    await userEvent.click(screen.getByText('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH_DIRECT'));
    await save();
    expect(updateMutate.mock.calls[0][0].data.entities).toEqual({
      scopeTypes: [],
      assetCombination: 'and',
      linkDepth: 'direct',
    });

    updateMutate.mockClear();
    await userEvent.click(
      screen.getByTestId('profile-editor-entity-filter-assets').querySelector('input')!
    );
    // No depth to pick when the selection does not narrow media.
    expect(screen.queryByTestId('profile-editor-entity-link-depth')).toBeNull();
    await save();
    expect(updateMutate.mock.calls[0][0].data.entities.assetCombination).toBe('none');
  });

  it('switching entities off removes the channel and the target', async () => {
    const withEntities = {
      ...profile([LEXICAL, { ...LEXICAL, channelId: 'entity', projection: 'entity' }]),
      // No `enabled` flag: the switch starts ON because the entity CHANNEL exists.
      entities: { scopeTypes: [], assetCombination: 'none', linkDepth: 'direct' },
      scope: { defaultScope: 'entities', userSelectable: false },
      targets: ['assets', 'entities'],
    } as unknown as SearchProfile;
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={withEntities} />);

    expect(entitiesSwitch().checked).toBe(true);
    const selectable = screen
      .getByTestId('profile-editor-scope-selectable')
      .querySelector('input') as HTMLInputElement;
    expect(selectable.checked).toBe(false);
    await userEvent.click(entitiesSwitch());
    await save();

    const data = updateMutate.mock.calls[0][0].data;
    expect(data.targets).not.toContain('entities');
    expect(data.channels.some((c: { channelId: string }) => c.channelId === 'entity')).toBe(false);
    // With no entity rail left, a default that needed one falls back to `auto`, so the
    // payload can never ask for a scope the profile cannot serve.
    expect(data.scope).toEqual({ defaultScope: 'all', userSelectable: false });
  });
});
