/**
 * Saving an untouched profile must not degrade it.
 *
 * `useUpdateSearchProfile` is a PUT, and the backend rebuilds the profile from the
 * request body alone (`_profile_from_wire`), so any field the body omits reverts to a
 * dataclass default. The editor's form owns roughly a third of a profile's fields, so
 * everything else has to be carried through explicitly.
 *
 * This is the same defect as the `targets: ['assets']` hardcoding covered by
 * `ProfileEditorDialog.targets.test.tsx`, and it fails the same silent way: open a tuned
 * profile, press Save, and boosts flatten, an ascending sort flips to descending,
 * highlight is dropped, slash-menu commands and ranking rules are erased, the
 * moment-merge span resets — with nothing on screen indicating any of it.
 *
 * Every assertion below fails against the previous payload builder.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CreateSearchProfileInput, SearchProfile } from '../types';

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

/**
 * The catalog has to expose the profile's own fields, or the pickers render them as
 * unavailable and the selections never load.
 */
const catalogField = (fieldId: string, mappingType: string, physical: string) => ({
  fieldId,
  displayName: fieldId,
  mappingType,
  sortMappingType: mappingType,
  sourcePath: null,
  operations: ['keyword', 'facet', 'sort'],
  physicalFields: { keyword: physical, facet: physical, sort: physical },
  fieldType: null,
  schemaId: null,
  bound: true,
  declaredBySchema: true,
  keywordEligible: true,
  facetEligible: true,
  sortable: true,
  suggestEligible: false,
  filterEligible: true,
  declaredCeiling: { keyword: true, facet: true, sort: true, suggest: false, filter: true },
});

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
  useBindableFields: () => ({
    data: {
      fields: [
        catalogField('fld-a-title', 'text', 'title'),
        catalogField('fld-a-updated', 'date', 'updated_at'),
        catalogField('fld-a-type', 'keyword', 'asset_type'),
      ],
    },
  }),
  useCreateSearchProfile: () => ({ mutateAsync: createMutate, isPending: false }),
  useUpdateSearchProfile: () => ({ mutateAsync: updateMutate, isPending: false }),
}));

import { ProfileEditorDialog } from '../components/ProfileEditorDialog';

/**
 * Deliberately NOT the positional convention: a hand-tuned boost on a non-required
 * field, in an order the payload builder would have recomputed.
 */
const TUNED_BINDING = {
  fieldId: 'fld-a-title',
  boost: 7.5,
  highlight: true,
  required: false,
};

/** A profile whose every non-form field holds a NON-default value. */
function tunedProfile(): SearchProfile {
  return {
    tenantId: 't-1',
    createdAt: '2026-08-01T00:00:00Z',
    updatedAt: '2026-08-01T00:00:00Z',
    profileId: 'sp-1',
    revision: 7,
    status: 'published',
    display: {
      name: 'Editorial',
      description: 'desc',
      icon: 'film',
      allowUserSelection: true,
    },
    availability: { selectionPermission: null, allowUserDefault: false },
    targets: ['assets', 'segments'],
    momentMerge: { enabled: false, maxSpanSeconds: 12 },
    retrievalPolicy: {
      searchMode: 'keyword',
      retrievalMode: 'channels' as const,
      semanticDefault: false,
      showSemanticToggle: false,
      keyword: {
        syntax: {
          implicitOperator: 'and',
          commaOperator: 'or',
          allowQuotedPhrases: false,
          allowExplicitOperators: true,
          allowedExplicitOperators: ['and', 'or', 'not'],
          allowNegation: false,
          allowParentheses: true,
          minimumShouldMatch: '2<75%',
          maxTerms: 20,
          maxOrGroups: 12,
        },
        fieldBindings: [TUNED_BINDING],
      },
    },
    // The authority. A vector lane is included so the test also pins that saving from a
    // text-only form does not delete it — a replace endpoint plus a partial channel list
    // is how a hybrid profile would silently become keyword-only.
    channels: [
      {
        channelId: 'asset',
        projection: 'asset',
        kind: 'lexical',
        keywordFields: [TUNED_BINDING],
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
      {
        channelId: 'video-visual',
        projection: 'asset',
        kind: 'vector',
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
    ],
    facets: [
      // A stored control that disagrees with what the type would derive.
      { fieldId: 'fld-a-type', control: 'range', required: true },
    ],
    sorts: [{ fieldId: 'fld-a-updated', defaultOrder: 'asc', required: true }],
    inlineCommands: [
      {
        commandId: 'cmd-rights',
        kind: 'searchFilter',
        label: 'Rights',
        description: '',
        aliases: ['r'],
        icon: null,
        priority: 10,
        fieldIds: ['fld-a-type'],
      },
    ],
    rankingRules: [
      {
        ruleId: 'rr-1',
        kind: 'documentBoost',
        when: { fieldId: 'fld-a-type', operator: 'equals', value: 'video' },
        boost: 2.5,
      },
    ],
    suggestFieldIds: ['fld-a-type'],
    degradations: [],
    isTenantDefault: false,
  };
}

/** RAC puts the test id on the wrapping label; clicking the input is what toggles. */
const pickerInput = (testId: string) =>
  screen.getByTestId(testId).querySelector('input[type="checkbox"]') as HTMLInputElement;

async function saveUntouched(profile: SearchProfile): Promise<CreateSearchProfileInput> {
  render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile} />);
  await userEvent.click(screen.getByTestId('profile-editor-save'));
  expect(updateMutate).toHaveBeenCalledTimes(1);
  return updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
}

beforeEach(() => {
  updateMutate.mockReset().mockResolvedValue({});
  createMutate.mockReset().mockResolvedValue({});
});

describe('keyword field bindings survive an untouched save', () => {
  it('keeps a hand-tuned boost instead of recomputing it from list position', async () => {
    const payload = await saveUntouched(tunedProfile());
    const lexical = payload.channels?.find((c) => c.kind === 'lexical');
    expect(lexical?.keywordFields?.[0]).toMatchObject({
      fieldId: 'fld-a-title',
      boost: 7.5,
      required: false,
      highlight: true,
    });
  });

  it('writes bindings to the channel, and never to the derived read-only view', async () => {
    // The server REFUSES `retrievalPolicy.keyword.fieldBindings` — it is emitted as a
    // flattening of the channels and accepting it would give one fact two authorities.
    // Sending it used to be silently discarded, which is how the picker became a control
    // that did nothing and left the profile publishing as `blocked`.
    const payload = await saveUntouched(tunedProfile());
    expect(payload.retrievalPolicy?.keyword).not.toHaveProperty('fieldBindings');
    expect(payload.channels?.some((c) => (c.keywordFields?.length ?? 0) > 0)).toBe(true);
  });

  it('never sends the derived searchMode, which the server rejects outright', async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.retrievalPolicy).not.toHaveProperty('searchMode');
  });

  it('carries a vector channel through a save from this text-only form', async () => {
    // `PUT` replaces the profile from the body, so omitting a lane deletes it. A form that
    // only authors keyword fields must still echo the semantic half or saving a hybrid
    // profile quietly makes it keyword-only.
    const vector = (await saveUntouched(tunedProfile())).channels?.find((c) => c.kind === 'vector');
    expect(vector).toMatchObject({
      channelId: 'video-visual',
      routeAlias: 'video-visual-current',
      dimensions: 1024,
    });
  });
});

describe('syntax knobs with no control survive', () => {
  it('carries every stored syntax value the form does not own', async () => {
    const syntax = (await saveUntouched(tunedProfile())).retrievalPolicy?.keyword?.syntax;
    expect(syntax).toMatchObject({
      allowQuotedPhrases: false,
      allowExplicitOperators: true,
      allowedExplicitOperators: ['and', 'or', 'not'],
      allowParentheses: true,
      minimumShouldMatch: '2<75%',
      maxOrGroups: 12,
    });
  });

  it('still applies the three knobs the form DOES own', async () => {
    const syntax = (await saveUntouched(tunedProfile())).retrievalPolicy?.keyword?.syntax;
    expect(syntax).toMatchObject({ implicitOperator: 'and', allowNegation: false, maxTerms: 20 });
  });
});

describe('facets and sorts keep their stored shape', () => {
  it('does not flip a stored ascending sort to descending', async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.sorts?.[0]).toMatchObject({
      fieldId: 'fld-a-updated',
      defaultOrder: 'asc',
      required: true,
    });
  });

  it("keeps the author's stored facet control", async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.facets?.[0]).toMatchObject({
      fieldId: 'fld-a-type',
      control: 'range',
      required: true,
    });
  });
});

describe('everything else the form has no control for survives', () => {
  it('preserves inline commands, ranking rules and suggest fields', async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.inlineCommands).toHaveLength(1);
    expect(payload.inlineCommands?.[0].commandId).toBe('cmd-rights');
    expect(payload.rankingRules).toHaveLength(1);
    expect(payload.rankingRules?.[0].boost).toBe(2.5);
    expect(payload.suggestFieldIds).toEqual(['fld-a-type']);
  });

  it('preserves the icon and the user-default flag', async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.display.icon).toBe('film');
    expect(payload.availability?.allowUserDefault).toBe(false);
  });

  it('preserves the moment-merge policy', async () => {
    const payload = await saveUntouched(tunedProfile());
    expect(payload.momentMerge).toEqual({ enabled: false, maxSpanSeconds: 12 });
  });
});

describe('the facet control of a NEWLY added field comes from its type', () => {
  it('gives a date field a range control, not a multiselect over timestamps', async () => {
    // The old rule compared the physical field to the literal string `created_at`, so
    // every other date — `updated_at` here — became a multiselect listing one bucket
    // per distinct instant.
    const profile = tunedProfile();
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile} />);

    await userEvent.click(pickerInput('profile-editor-facets-fld-a-updated'));
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    const added = payload.facets?.find((f) => f.fieldId === 'fld-a-updated');
    expect(payload.facets?.map((f) => f.fieldId)).toContain('fld-a-updated');
    expect(added?.control).toBe('range');
  });

  it('gives a keyword field a multiselect', async () => {
    const profile = tunedProfile();
    // Drop the stored facet so the field is treated as newly added.
    profile.facets = [];
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} profile={profile} />);

    await userEvent.click(pickerInput('profile-editor-facets-fld-a-type'));
    await userEvent.click(screen.getByTestId('profile-editor-save'));

    const payload = updateMutate.mock.calls[0][0].data as CreateSearchProfileInput;
    expect(payload.facets?.find((f) => f.fieldId === 'fld-a-type')?.control).toBe('multiselect');
  });
});
