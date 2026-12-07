/**
 * The field pickers filter the already-loaded catalog by name, id or physical field.
 *
 * A tenant's catalog can run to hundreds of fields, and each picker is a scrolling list of
 * switches; without a filter an author scrolls to find one name. The filter narrows what is
 * shown and never what is selected.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { BindableField } from '../types';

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

vi.mock('@/features/settings/search-providers/api', () => ({
  useSearchProviders: () => ({
    data: { providers: [], availability: null, maxProvidersPerTenant: 1 },
  }),
}));

function field(fieldId: string, displayName: string, physical: string): BindableField {
  return {
    fieldId,
    displayName,
    projection: 'asset',
    mappingType: 'text',
    sortMappingType: 'keyword',
    sourcePath: `payload.${physical}`,
    operations: ['keyword'],
    physicalFields: {
      keyword: physical,
      facet: `${physical}.keyword`,
      sort: `${physical}.keyword`,
    },
    fieldType: 'string',
    schemaId: 'asset-core',
    bound: true,
    declaredBySchema: true,
    keywordEligible: true,
    facetEligible: true,
    sortable: true,
    suggestEligible: true,
    filterEligible: true,
    declaredCeiling: { keyword: true, facet: true, sort: true, suggest: true, filter: true },
  };
}

const FIELDS = [
  field('fld-a-title', 'Title', 'title'),
  field('fld-a-codec', 'Video Codec', 'technical.codec'),
  field('fld-a-tags', 'Tags', 'tags'),
];

vi.mock('../api', () => ({
  useAuthoringVectorIndexes: () => ({ data: { items: [] }, isLoading: false }),
  useBindableFields: () => ({ data: { projections: [], schemaAvailable: true, fields: FIELDS } }),
  useCreateSearchProfile: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateSearchProfile: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

import { ProfileEditorDialog } from '../components/ProfileEditorDialog';

function keywordPicker() {
  return screen.getByTestId('profile-editor-keyword');
}

describe('FieldPicker filter', () => {
  it('lists every option before anything is typed', () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    const picker = keywordPicker();
    for (const id of ['fld-a-title', 'fld-a-codec', 'fld-a-tags']) {
      expect(within(picker).getByTestId(`profile-editor-keyword-${id}`)).toBeInTheDocument();
    }
  });

  it('narrows by display name, case-insensitively', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    const picker = keywordPicker();
    await userEvent.type(
      within(picker).getByLabelText('SEARCH_PROFILES.EDITOR.FILTER_FIELDS'),
      'CODEC'
    );
    expect(within(picker).getByTestId('profile-editor-keyword-fld-a-codec')).toBeInTheDocument();
    expect(within(picker).queryByTestId('profile-editor-keyword-fld-a-title')).toBeNull();
  });

  it('narrows by physical field', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    const picker = keywordPicker();
    await userEvent.type(
      within(picker).getByLabelText('SEARCH_PROFILES.EDITOR.FILTER_FIELDS'),
      'tags'
    );
    expect(within(picker).getByTestId('profile-editor-keyword-fld-a-tags')).toBeInTheDocument();
    expect(within(picker).queryByTestId('profile-editor-keyword-fld-a-codec')).toBeNull();
  });

  it('says so when nothing matches', async () => {
    render(<ProfileEditorDialog isOpen onClose={vi.fn()} />);
    const picker = keywordPicker();
    await userEvent.type(
      within(picker).getByLabelText('SEARCH_PROFILES.EDITOR.FILTER_FIELDS'),
      'zzz'
    );
    expect(within(picker).getByText('SEARCH_PROFILES.EDITOR.NO_FIELDS_MATCH')).toBeInTheDocument();
  });
});
