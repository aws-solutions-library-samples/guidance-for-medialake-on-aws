/**
 * The resolution ladder for `hideEmptyFields` / `hideWhenEmpty`, the empty-value rule the
 * metadata fields share with the em dash, the two column filters, and the provider that
 * the builder's preview turns off.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { useState } from 'react';
import { BUILT_IN_SECTION_DEFAULTS, resolveSectionFlags } from '../sectionFlags';
import {
  SectionVisibilityProvider,
  useHiddenSectionIds,
  useReportSectionEmpty,
} from '../SectionVisibilityContext';
import { isEmptyFieldValue, withoutEmptyEntries } from '../metadata/metadataSectionModel';
import { populatedEdgeColumns } from '../relationships/relationshipSectionModel';
import { populatedAssetColumns } from '../assets/assetSectionModel';
import type { AssetSectionRow, RelationshipSectionRow } from '../../api';

describe('resolveSectionFlags', () => {
  it('uses the built-ins when neither the section nor the page says anything', () => {
    expect(resolveSectionFlags({})).toEqual({ hideEmptyFields: true, hideWhenEmpty: false });
    expect(BUILT_IN_SECTION_DEFAULTS).toEqual({ hideEmptyFields: true, hideWhenEmpty: false });
  });

  it('lets the page default win over the built-in', () => {
    expect(resolveSectionFlags({}, { hideEmptyFields: false, hideWhenEmpty: true })).toEqual({
      hideEmptyFields: false,
      hideWhenEmpty: true,
    });
  });

  it('lets the section win over the page default, in both directions', () => {
    const page = { hideEmptyFields: false, hideWhenEmpty: true };
    expect(resolveSectionFlags({ hideEmptyFields: true, hideWhenEmpty: false }, page)).toEqual({
      hideEmptyFields: true,
      hideWhenEmpty: false,
    });
  });

  it('resolves each flag on its own', () => {
    expect(resolveSectionFlags({ hideWhenEmpty: true }, { hideEmptyFields: false })).toEqual({
      hideEmptyFields: false,
      hideWhenEmpty: true,
    });
  });

  it('ignores a value that is not a boolean', () => {
    const section = { hideEmptyFields: 'false', hideWhenEmpty: null } as never;
    expect(resolveSectionFlags(section)).toEqual({ hideEmptyFields: true, hideWhenEmpty: false });
  });
});

describe('isEmptyFieldValue / withoutEmptyEntries', () => {
  it.each([null, undefined, '', '  ', [], {}])('treats %j as no value', (value) => {
    expect(isEmptyFieldValue(value)).toBe(true);
  });

  it.each([0, false, 'x', [0], { a: 1 }])('treats %j as a value', (value) => {
    expect(isEmptyFieldValue(value)).toBe(false);
  });

  it('keeps an empty field the caller says must stay', () => {
    const entries = [
      ['a', 'x'],
      ['b', ''],
      ['c', null],
    ] as const;
    expect(withoutEmptyEntries(entries, true, (field) => field === 'c').map(([k]) => k)).toEqual([
      'a',
      'c',
    ]);
    expect(withoutEmptyEntries(entries, false, () => false)).toHaveLength(3);
  });
});

describe('populatedEdgeColumns', () => {
  const columns = [
    { field: 'role', label: 'Role' },
    { field: 'character', label: 'Character' },
    { field: 'billing', label: 'Billing' },
  ];
  const row = (metadata: Record<string, unknown>) => ({ metadata }) as RelationshipSectionRow;

  it('drops columns no row fills and keeps the authored order', () => {
    const kept = populatedEdgeColumns(
      columns,
      [row({ billing: 'First' }), row({ role: 'Lead' })],
      true
    );
    expect(kept.map((c) => c.field)).toEqual(['role', 'billing']);
  });

  it('keeps everything when off, and when there are no rows to judge', () => {
    expect(populatedEdgeColumns(columns, [row({})], false)).toHaveLength(3);
    expect(populatedEdgeColumns(columns, [], true)).toHaveLength(3);
  });
});

describe('populatedAssetColumns', () => {
  const row = (overrides: Partial<AssetSectionRow>) =>
    ({ relationshipType: '', createdAt: null, metadata: {}, ...overrides }) as AssetSectionRow;

  it('judges Role and Linked per loaded row', () => {
    expect(populatedAssetColumns([row({}), row({ relationshipType: 'hasPhoto' })], true)).toEqual({
      role: true,
      at: false,
      linked: false,
    });
  });

  it('draws all three when off or with no rows', () => {
    expect(populatedAssetColumns([row({})], false)).toEqual({ role: true, at: true, linked: true });
    expect(populatedAssetColumns([], true)).toEqual({ role: true, at: true, linked: true });
  });
});

describe('SectionVisibilityProvider', () => {
  function Reporter({ hideWhenEmpty }: { hideWhenEmpty?: boolean }) {
    useReportSectionEmpty({ id: 's1', hideWhenEmpty }, true);
    return null;
  }
  function Hidden() {
    return <span data-testid="hidden">{[...useHiddenSectionIds()].join(',')}</span>;
  }

  it('collects a section that reports empty with hideWhenEmpty on', () => {
    render(
      <SectionVisibilityProvider>
        <Reporter hideWhenEmpty />
        <Hidden />
      </SectionVisibilityProvider>
    );
    expect(screen.getByTestId('hidden')).toHaveTextContent('s1');
  });

  it('ignores the report when hideWhenEmpty is off, and honours the page default', () => {
    const { unmount } = render(
      <SectionVisibilityProvider>
        <Reporter />
        <Hidden />
      </SectionVisibilityProvider>
    );
    expect(screen.getByTestId('hidden')).toBeEmptyDOMElement();
    unmount();
    render(
      <SectionVisibilityProvider defaults={{ hideWhenEmpty: true }}>
        <Reporter />
        <Hidden />
      </SectionVisibilityProvider>
    );
    expect(screen.getByTestId('hidden')).toHaveTextContent('s1');
  });

  it('hides nothing in the builder preview, which has to draw every section', () => {
    render(
      <SectionVisibilityProvider drawEmptySections>
        <Reporter hideWhenEmpty />
        <Hidden />
      </SectionVisibilityProvider>
    );
    expect(screen.getByTestId('hidden')).toBeEmptyDOMElement();
  });

  it('brings a section back when it stops reporting empty', async () => {
    function Toggle() {
      const [empty, setEmpty] = useState(true);
      useReportSectionEmpty({ id: 's1', hideWhenEmpty: true }, empty);
      return (
        <button type="button" onClick={() => setEmpty(false)}>
          fill
        </button>
      );
    }
    render(
      <SectionVisibilityProvider>
        <Toggle />
        <Hidden />
      </SectionVisibilityProvider>
    );
    expect(screen.getByTestId('hidden')).toHaveTextContent('s1');
    await userEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(screen.getByTestId('hidden')).toBeEmptyDOMElement());
  });
});
