/**
 * What a profile SEARCHES, and the silent downgrade this control replaced.
 *
 * `targets` decides whether the search page renders the blended list — asset rows and
 * timed moment rows in one ranking — because the page reads the resolved profile's
 * capabilities rather than inspecting whatever the first page of results contained.
 *
 * It used to be hardcoded to `['assets']` in the editor's payload builder, on create
 * AND on update. The consequence was not a missing feature but a destructive one:
 * opening the tenant's blended profile in this dialog and pressing Save silently
 * rewrote it to asset-only, and the moment rows disappeared from search with nothing
 * in the UI to explain why. The seeded profile ships with both targets, so the only
 * thing standing between a working blended search and a broken one was nobody
 * happening to edit it.
 *
 * Hence the two load-bearing tests here: the control REFLECTS the stored value, and
 * saving an untouched dialog PRESERVES it.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { SearchProfile } from '../types';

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

function profileWithTargets(targets: string[]): SearchProfile {
  return {
    tenantId: 't-1',
    createdAt: '2026-08-01T00:00:00Z',
    updatedAt: '2026-08-01T00:00:00Z',
    profileId: 'sp-1',
    revision: 2,
    status: 'published',
    display: { name: 'Editorial', description: '', icon: null, allowUserSelection: true },
    availability: { selectionPermission: null, allowUserDefault: true },
    targets,
    momentMerge: { enabled: true, maxSpanSeconds: 30 },
    retrievalPolicy: {
      searchMode: 'keyword',
      retrievalMode: 'channels' as const,
      semanticDefault: false,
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
        // Non-empty: the editor refuses to save a profile with no keyword field, and
        // that guard is not what these tests are about.
        fieldBindings: [{ fieldId: 'fld-a-title', boost: 3, highlight: true, required: true }],
      },
    },
    // The authority for the flattened view above. Present so the fixture describes a
    // response the API can actually produce.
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

const segmentsToggle = () => screen.getByTestId('profile-editor-searches-segments');
/** RAC puts the test id on the wrapping label; the checked state lives on the input. */
const segmentsToggleInput = () =>
  segmentsToggle().querySelector('input[type="checkbox"]') as HTMLInputElement;

beforeEach(() => {
  updateMutate.mockReset().mockResolvedValue({});
  createMutate.mockReset().mockResolvedValue({});
});

describe('the control reflects what the profile already searches', () => {
  it('is off for an asset-only profile', () => {
    render(
      <ProfileEditorDialog isOpen onClose={vi.fn()} profile={profileWithTargets(['assets'])} />
    );
    expect(segmentsToggleInput()).not.toBeChecked();
  });

  it('is ON for a blended profile', () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWithTargets(['assets', 'segments'])}
      />
    );
    expect(segmentsToggleInput()).toBeChecked();
  });

  it('is off on a new profile', () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    expect(segmentsToggleInput()).not.toBeChecked();
  });

  it('is offered regardless of search mode, unlike the Semantic switch', () => {
    // Searching timed content is a keyword capability — it has nothing to do with
    // vectors — so gating it on mode would hide it from every profile that works today.
    render(
      <ProfileEditorDialog isOpen onClose={vi.fn()} profile={profileWithTargets(['assets'])} />
    );
    expect(segmentsToggle()).toBeInTheDocument();
    expect(screen.queryByTestId('profile-editor-show-semantic-toggle')).not.toBeInTheDocument();
  });
});

describe('what the payload sends', () => {
  it('PRESERVES segments when a blended profile is saved untouched', async () => {
    // The regression. Against the previous source this fails with ['assets'].
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWithTargets(['assets', 'segments'])}
      />
    );

    await userEvent.click(screen.getByTestId('profile-editor-save'));

    expect(updateMutate).toHaveBeenCalledTimes(1);
    expect(updateMutate.mock.calls[0][0].data.targets).toEqual(['assets', 'segments']);
  });

  it('turns a blended profile into an asset-only one when switched off', async () => {
    render(
      <ProfileEditorDialog
        isOpen
        onClose={vi.fn()}
        profile={profileWithTargets(['assets', 'segments'])}
      />
    );

    await userEvent.click(segmentsToggleInput());
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    expect(updateMutate.mock.calls[0][0].data.targets).toEqual(['assets']);
  });

  it('turns an asset-only profile into a blended one when switched on', async () => {
    render(
      <ProfileEditorDialog isOpen onClose={vi.fn()} profile={profileWithTargets(['assets'])} />
    );

    await userEvent.click(segmentsToggleInput());
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    expect(updateMutate.mock.calls[0][0].data.targets).toEqual(['assets', 'segments']);
  });

  it('always sends assets, so a profile can never target nothing', async () => {
    // A profile with no targets answers every query with nothing, which reads as an
    // empty index. Assets are therefore implicit rather than a second switch.
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profileWithTargets([])} />);

    await userEvent.click(screen.getByTestId('profile-editor-save'));

    expect(updateMutate.mock.calls[0][0].data.targets).toContain('assets');
  });
});
