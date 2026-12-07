/**
 * The search mode control in the profile editor, and what it lets an author promise.
 *
 * A profile's mode decides whether the search bar's Semantic switch exists at all, so the
 * editor must not let an author enable a switch their mode cannot honour. The two tests
 * that matter most are the payload ones: a keyword profile must send
 * `showSemanticToggle: false` even when the stored row says otherwise, because otherwise a
 * mode change silently leaves a live switch behind that changes nothing.
 *
 * The RAC `Select` popover is not driven here — mode changes are exercised through the
 * profile prop, which is the same state the control writes to.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CreateSearchProfileInput, SearchMode, SearchProfile } from '../types';

// The semantic-channel picker lists vector indexes; none are needed here.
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

const updateMutate = vi.fn();
const createMutate = vi.fn();
// The knowledge-base switch reads the tenant's providers. Mocked EMPTY so these
// tests keep exercising the dialog they were written for; the switch's own
// behaviour is covered in ProfileEditorDialog.knowledgeBase.test.tsx.
vi.mock('@/features/settings/search-providers/api', () => ({
  useSearchProviders: () => ({
    data: { providers: [], availability: null, maxProvidersPerTenant: 1 },
  }),
}));

vi.mock('../api', () => ({
  useAuthoringVectorIndexes: () => ({ data: { items: [] }, isLoading: false }),
  useBindableFields: () => ({ data: { fields: [] } }),
  useCreateSearchProfile: () => ({ mutateAsync: createMutate, isPending: false }),
  useUpdateSearchProfile: () => ({ mutateAsync: updateMutate, isPending: false }),
}));

import { ProfileEditorDialog } from '../components/ProfileEditorDialog';

function profileWith(overrides: {
  searchMode: SearchMode;
  showSemanticToggle: boolean;
}): SearchProfile {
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
      searchMode: overrides.searchMode,
      retrievalMode: 'channels' as const,
      semanticDefault: false,
      showSemanticToggle: overrides.showSemanticToggle,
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
        // Non-empty: the editor refuses to save a profile with no keyword field, and that
        // guard is not what these tests are about.
        fieldBindings: [{ fieldId: 'fld-a-title', boost: 3, highlight: true, required: true }],
      },
    },
    // The authority for the flattened view above, and for the derived `searchMode`: a
    // fixture that claims `hybrid` without a vector channel describes a profile the server
    // cannot produce, because the mode IS the set of channel kinds.
    channels: [
      {
        channelId: 'asset',
        projection: 'asset',
        kind: 'lexical',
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
      },
      // Present only for the modes that HAVE a semantic half, so the fixture's channel
      // set and its `searchMode` agree.
      ...(overrides.searchMode === 'keyword'
        ? []
        : [
            {
              channelId: 'video-visual',
              projection: 'asset',
              kind: 'vector' as const,
              keywordFields: [],
              namespaces: [],
              retrieveDepth: 50,
              routeAlias: 'video-visual-current',
              indexId: null,
              embeddingSetId: 'es-1',
              modelId: 'twelvelabs.marengo',
              modelVersion: '2.7',
              dimensions: 1024,
              modalities: ['visual'],
              representationIds: [],
            },
          ]),
    ],
    facets: [],
    sorts: [],
    inlineCommands: [],
    rankingRules: [],
    suggestFieldIds: [],
    degradations: [],
    isTenantDefault: false,
  };
}

const semanticToggle = () => screen.queryByTestId('profile-editor-show-semantic-toggle');
/** RAC puts the test id on the wrapping label; the checked state lives on the input. */
const semanticToggleInput = () =>
  semanticToggle()?.querySelector('input[type="checkbox"]') as HTMLInputElement | undefined;

beforeEach(() => {
  updateMutate.mockReset().mockResolvedValue({});
  createMutate.mockReset().mockResolvedValue({});
});

describe('which modes may offer the Semantic switch', () => {
  it('does not offer it on a new profile, which starts in keyword', () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    expect(semanticToggle()).not.toBeInTheDocument();
    expect(screen.queryByTestId('profile-editor-mode-warning')).not.toBeInTheDocument();
  });

  it('does not offer it on a keyword profile', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'keyword', showSemanticToggle: false })}
      />
    );
    expect(semanticToggle()).not.toBeInTheDocument();
  });

  it('offers it on a hybrid profile, reflecting what the profile already asked for', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'hybrid', showSemanticToggle: true })}
      />
    );
    expect(semanticToggleInput()).toBeChecked();
  });

  it('offers it on an embedding profile', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'embedding', showSemanticToggle: false })}
      />
    );
    expect(semanticToggleInput()).not.toBeChecked();
  });
});

describe('what the chosen mode will do at publish', () => {
  /** The fixture with its vector lane stripped of its query model — declared, unrunnable. */
  function withUnrunnableVectorLane(profile: SearchProfile, keepLexical = true): SearchProfile {
    return {
      ...profile,
      channels: profile.channels
        .filter((c) => keepLexical || c.kind !== 'lexical')
        .map((c) => (c.kind === 'vector' ? { ...c, modelId: null } : c)),
    };
  }

  it('says nothing when every semantic lane can run — an index lane is a working read path', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'hybrid', showSemanticToggle: false })}
      />
    );
    expect(screen.getByTestId('profile-editor-search-mode')).toHaveTextContent(
      'SEARCH_PROFILES.EDITOR.MODE_HYBRID'
    );
    expect(screen.queryByTestId('profile-editor-mode-warning')).not.toBeInTheDocument();
  });

  it('warns that a hybrid profile will run its keyword half only when a lane cannot run', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={withUnrunnableVectorLane(
          profileWith({ searchMode: 'hybrid', showSemanticToggle: false })
        )}
      />
    );
    expect(screen.getByTestId('profile-editor-mode-warning')).toHaveTextContent(
      'SEARCH_PROFILES.EDITOR.MODE_HYBRID_WARNING'
    );
  });

  it('warns that an embedding profile cannot run at all — said before saving, not after', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={withUnrunnableVectorLane(
          profileWith({ searchMode: 'embedding', showSemanticToggle: false }),
          false
        )}
      />
    );
    expect(screen.getByTestId('profile-editor-mode-warning')).toHaveTextContent(
      'SEARCH_PROFILES.EDITOR.MODE_EMBEDDING_WARNING'
    );
  });
});

describe('the saved payload', () => {
  it('carries the toggle a semantic profile asked for, without the derived mode', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'hybrid', showSemanticToggle: true })}
      />
    );
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    expect(updateMutate).toHaveBeenCalledTimes(1);
    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.retrievalPolicy).toMatchObject({ showSemanticToggle: true });
    // `searchMode` follows the declared channels and the server REJECTS it as an input.
    // Asserting it was present is what let the dialog ship sending a key that 400'd every
    // create and update.
    expect(payload.retrievalPolicy).not.toHaveProperty('searchMode');
  });

  it('forces the toggle off in keyword mode, whatever the stored row claims', async () => {
    // A row left behind by a profile that used to be hybrid. Re-saving it must not carry
    // the stale flag forward: the switch is not on screen, so nobody can turn it off.
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'keyword', showSemanticToggle: true })}
      />
    );
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.retrievalPolicy).toMatchObject({ showSemanticToggle: false });
    expect(payload.retrievalPolicy).not.toHaveProperty('searchMode');
  });

  it('turning the switch off leaves the mode alone — the two are configured separately', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWith({ searchMode: 'hybrid', showSemanticToggle: true })}
      />
    );
    await userEvent.click(semanticToggleInput()!);
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.retrievalPolicy).toMatchObject({ showSemanticToggle: false });
    // The mode is not the dialog's to send at all — turning the switch off cannot and
    // must not restate it.
    expect(payload.retrievalPolicy).not.toHaveProperty('searchMode');
    // And the vector lane that MAKES it hybrid is still there: the switch controls
    // whether the toggle is offered, not whether the profile retrieves embeddings.
    expect(payload.channels?.some((c) => c.kind === 'vector')).toBe(true);
  });
});
