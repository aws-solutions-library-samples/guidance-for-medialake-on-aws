/**
 * Table view on a SERVER-ordered showcase (the assets page): header clicks report the sort
 * to the owner instead of re-sorting the loaded rows, only server-sortable columns offer a
 * sort, and the header shows the order the rows are actually in.
 */
import { describe, expect, it, vi, afterEach } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { AssetCardData } from '@/shared/components/cards';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/features/me/hooks/useFavoriteStatus', () => ({
  useFavoriteStatus: () => ({
    favoriteIds: new Set(),
    isFavorite: () => false,
    isKnown: () => true,
    isLoading: false,
  }),
}));
vi.mock('@/shared/components/cards/status/useAssetStatusLive', () => ({
  useAssetStatusLive: () => ({ isLive: false }),
}));
vi.mock('@/features/asset-bin', () => ({ useAssetBinActions: () => ({ addItems: vi.fn() }) }));
const m = vi.hoisted(() => ({ canDelete: true, requestBulkDelete: vi.fn() }));
vi.mock('@/shared/components/cards/actions/useAssetCardActions', () => ({
  useAssetCardActions: () => ({
    getActions: () => [],
    dialogs: null,
    canDeleteAsset: () => m.canDelete,
    requestBulkDelete: m.requestBulkDelete,
  }),
}));
vi.mock('@/stores/cardPreferencesStore', async () => ({
  ...(await vi.importActual<Record<string, unknown>>('@/stores/cardPreferencesStore')),
  useViewMode: () => 'table',
  // The shared CLIENT preference — must be ignored on a server-ordered table.
  useSortField: () => 'name',
  useSortDirection: () => 'asc',
}));

import { AssetShowcase } from '../AssetShowcase';

function asset(id: string, filename: string): AssetCardData {
  return {
    id,
    filename,
    fileType: 'Video',
    dateCreated: '',
    dateModified: '',
    type: 'video',
    tags: [],
  };
}

// Deliberately NOT name-ordered: the server sent newest first.
const ROWS = [asset('z', 'zebra'), asset('a', 'apple'), asset('m', 'mango')];

function rowNames(): string[] {
  return screen
    .getAllByRole('row')
    .slice(1)
    .map((r) => within(r).queryByText(/zebra|apple|mango/)?.textContent ?? '')
    .filter(Boolean);
}

function renderTable(overrides: Partial<Parameters<typeof AssetShowcase>[0]> = {}) {
  const onSortChange = vi.fn();
  const utils = render(
    <AssetShowcase
      assets={ROWS}
      screenContext="assets"
      serverOrdered
      sort={{ field: 'dateCreated', direction: 'desc' }}
      sortableFields={['dateCreated', 'dateModified', 'name']}
      onSortChange={onSortChange}
      {...overrides}
    />
  );
  return { ...utils, onSortChange };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  m.canDelete = true;
});

describe('server-ordered table sorting', () => {
  it('shows rows in server order and marks the active server sort', () => {
    renderTable();
    expect(rowNames()).toEqual(['zebra', 'apple', 'mango']);
    expect(screen.getByRole('columnheader', { name: /FIELDS.DATE_CREATED/ })).toHaveAttribute(
      'aria-sort',
      'descending'
    );
  });

  it('a header click asks the owner to re-sort and does NOT reorder in the browser', async () => {
    const user = userEvent.setup();
    const { onSortChange } = renderTable();
    await user.click(screen.getByRole('columnheader', { name: /FIELDS.FILENAME/ }));
    expect(onSortChange).toHaveBeenCalledWith({ field: 'name', direction: 'asc' });
    // Still server order: the new order arrives with the refetch, not from a client sort.
    expect(rowNames()).toEqual(['zebra', 'apple', 'mango']);
  });

  it('clearing a header sort reports null so the owner restores its default', async () => {
    const user = userEvent.setup();
    const { onSortChange } = renderTable();
    // dateCreated is already descending; the 3-state cycle clears it next.
    await user.click(screen.getByRole('columnheader', { name: /FIELDS.DATE_CREATED/ }));
    expect(onSortChange).toHaveBeenLastCalledWith(null);
  });

  it('columns the server cannot sort by offer no sort', () => {
    renderTable();
    for (const name of [/FIELDS.FILE_TYPE/, /FIELDS.FILE_SIZE/, /FIELD.STATUS/]) {
      expect(screen.getByRole('columnheader', { name })).not.toHaveAttribute('aria-sort');
    }
  });

  it('Name is not sortable when the profile cannot serve it', () => {
    renderTable({ sortableFields: ['dateCreated', 'dateModified'] });
    expect(screen.getByRole('columnheader', { name: /FIELDS.FILENAME/ })).not.toHaveAttribute(
      'aria-sort'
    );
  });

  it('the header follows an external sort change (sort menu / URL)', () => {
    const { rerender, onSortChange } = renderTable();
    rerender(
      <AssetShowcase
        assets={ROWS}
        screenContext="assets"
        serverOrdered
        sort={{ field: 'name', direction: 'asc' }}
        sortableFields={['dateCreated', 'dateModified', 'name']}
        onSortChange={onSortChange}
      />
    );
    expect(screen.getByRole('columnheader', { name: /FIELDS.FILENAME/ })).toHaveAttribute(
      'aria-sort',
      'ascending'
    );
    expect(screen.getByRole('columnheader', { name: /FIELDS.DATE_CREATED/ })).toHaveAttribute(
      'aria-sort',
      'none'
    );
  });
});

describe('client-ordered table (other surfaces) keeps client sorting', () => {
  it('a header click re-sorts in the browser', async () => {
    const user = userEvent.setup();
    render(<AssetShowcase assets={ROWS} screenContext="assets" />);
    await user.click(screen.getByRole('columnheader', { name: /FIELDS.FILE_TYPE/ }));
    expect(screen.getByRole('columnheader', { name: /FIELDS.FILE_TYPE/ })).toHaveAttribute(
      'aria-sort',
      'ascending'
    );
  });
});

describe('table bulk delete', () => {
  it('sends the selected rows to the bulk delete confirmation', async () => {
    const user = userEvent.setup();
    renderTable();
    const checkboxes = screen.getAllByRole('checkbox');
    // [0] is select-all; select the first two rows.
    await user.click(checkboxes[1]);
    await user.click(checkboxes[2]);
    await user.click(screen.getByRole('button', { name: /CARD_ACTIONS.BULK_DELETE/ }));
    expect(m.requestBulkDelete).toHaveBeenCalledWith([ROWS[0], ROWS[1]]);
  });

  it('is greyed out when no selected row may be deleted', async () => {
    m.canDelete = false;
    const user = userEvent.setup();
    renderTable();
    await user.click(screen.getAllByRole('checkbox')[1]);
    expect(screen.getByRole('button', { name: /CARD_ACTIONS.BULK_DELETE/ })).toBeDisabled();
  });
});
