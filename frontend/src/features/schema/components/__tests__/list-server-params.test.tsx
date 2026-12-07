/**
 * The three catalog lists hand their filters and the grid's sort to the SERVER hooks,
 * rather than narrowing or ordering the rows already loaded.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { SortingState } from '@tanstack/react-table';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(value: T) => value }));

// The filter control is replaced by a button that picks two values, so the test drives the
// list's state rather than a popover.
vi.mock('@/shared/components/filters', () => ({
  FilterBar: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  FilterField: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  FilterMultiSelect: ({
    label,
    options,
    onChange,
  }: {
    label: string;
    options: Array<{ value: string }>;
    onChange: (v: string[]) => void;
  }) => (
    <button type="button" onClick={() => onChange(options.slice(0, 2).map((o) => o.value))}>
      {label}
    </button>
  ),
}));

let lastSortingChange: ((s: SortingState) => void) | undefined;
vi.mock('@/shared/components/ui/data-grid', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/data-grid')>();
  return {
    ...actual,
    DataGrid: () => null,
    DataGridToolbar: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    useInfiniteListAdapter: () => ({ rows: [] }),
    useDataGrid: (options: { onSortingChange?: (s: SortingState) => void }) => {
      lastSortingChange = options.onSortingChange;
      return {};
    },
  };
});

const blocksArgs = vi.fn();
const fieldsArgs = vi.fn();
const profilesArgs = vi.fn();
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    ...actual,
    useSchemaBlocksInfinite: (o: unknown) => (blocksArgs(o), { hasNextPage: false }),
    useSchemaFieldsInfinite: (o: unknown) => (fieldsArgs(o), { hasNextPage: false }),
    useSchemaProfilesInfinite: (o: unknown) => (profilesArgs(o), { hasNextPage: false }),
  };
});

import { BlocksList } from '../BlocksList';
import { FieldsList } from '../FieldsList';
import { ProfilesList } from '../ProfilesList';

const last = (fn: ReturnType<typeof vi.fn>) => fn.mock.calls[fn.mock.calls.length - 1]?.[0];

beforeEach(() => {
  blocksArgs.mockReset();
  fieldsArgs.mockReset();
  profilesArgs.mockReset();
  lastSortingChange = undefined;
});

describe('BlocksList', () => {
  it('sends the plane multi-select and the column sort to the server', async () => {
    render(<BlocksList />);
    await userEvent.click(screen.getByText('BLOCKS.FILTERS.PLANE_LABEL'));
    expect(last(blocksArgs).plane).toEqual(['asset', 'segment']);

    act(() => lastSortingChange?.([{ id: 'latestMajor', desc: true }]));
    expect(last(blocksArgs).sort).toBe('-latestMajor');
  });
});

describe('FieldsList', () => {
  it('sends the type filter and the column sort to the server', async () => {
    render(<FieldsList />);
    await userEvent.click(screen.getByText('FIELDS.FILTERS.TYPE_LABEL'));
    expect(last(fieldsArgs).type).toEqual(['string', 'text']);

    act(() => lastSortingChange?.([{ id: 'fieldId', desc: false }]));
    expect(last(fieldsArgs).sort).toBe('fieldId');
  });
});

describe('ProfilesList', () => {
  it('sends search and sort to the server', async () => {
    render(<ProfilesList />);
    await userEvent.type(screen.getByLabelText('PROFILES.FILTERS.SEARCH_LABEL'), 'video');
    expect(last(profilesArgs).search).toBe('video');

    act(() => lastSortingChange?.([{ id: 'profileId', desc: true }]));
    expect(last(profilesArgs).sort).toBe('-profileId');
  });

  it('sends no sort for a column the server cannot order by', () => {
    render(<ProfilesList />);
    act(() => lastSortingChange?.([{ id: 'mounts', desc: false }]));
    expect(last(profilesArgs).sort).toBeUndefined();
  });
});
