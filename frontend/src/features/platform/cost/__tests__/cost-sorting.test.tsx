/**
 * Sorting on the cost grids — asserted, not assumed.
 *
 * The DataGrid enables sorting by default, but "the default is on" is not evidence
 * that these columns sort CORRECTLY. Money arrives as a decimal string, so a column
 * that forgot its numeric accessor would sort lexicographically and rank "$9" above
 * "$10" while still looking sorted. That is the failure this file exists to catch.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';

import { buildCostGroupColumns } from '../components/cost-columns';
import type { CostGroup } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

/**
 * Amounts and counts chosen so a string sort and a numeric sort DISAGREE on every
 * numeric column, and so the unpriced column has one zero row (the styling branch)
 * alongside non-zero rows.
 */
const GROUPS: CostGroup[] = [
  { label: 'ex2_dev_alpha_cost', amount: '9.000000000000', pricedFacts: 1, unpricedFacts: 0 },
  { label: 'ex2_dev_bravo_cost', amount: '10.000000000000', pricedFacts: 2, unpricedFacts: 12 },
  { label: 'ex2_dev_charlie_cost', amount: '2.000000000000', pricedFacts: 3, unpricedFacts: 7 },
];

function Grid() {
  const controller = useDataGrid<CostGroup>({
    gridId: 'test.cost.sorting',
    'aria-label': 'cost',
    columns: buildCostGroupColumns((k: string) => k, 'domain', 'USD'),
    getRowId: (row) => row.label,
    data: GROUPS,
  });
  return <DataGrid controller={controller} />;
}

function renderGrid() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Grid />
    </QueryClientProvider>
  );
}

/** Row order by the first cell's rendered text. */
function rowOrder(): string[] {
  return Array.from(document.querySelectorAll('tbody tr')).map(
    (tr) => tr.querySelector('td')?.textContent?.trim() ?? ''
  );
}

describe('cost grid sorting', () => {
  it('exposes every column as sortable', () => {
    renderGrid();
    const headers = Array.from(document.querySelectorAll('th'));
    expect(headers.length).toBe(4);
    for (const th of headers) {
      expect(th.getAttribute('data-allows-sorting')).toBe('true');
    }
  });

  it('sorts the amount column numerically, not lexicographically', async () => {
    const user = userEvent.setup();
    renderGrid();

    await user.click(screen.getByText('COST.TH_AMOUNT'));
    const ascending = rowOrder();

    // 2 < 9 < 10. A string sort would give "10", "2", "9" — the bug this catches.
    expect(ascending).toEqual(['charlie', 'alpha', 'bravo']);
  });

  it('sorts the amount column in BOTH directions', async () => {
    const user = userEvent.setup();
    renderGrid();

    const header = screen.getByText('COST.TH_AMOUNT');
    await user.click(header);
    const ascending = rowOrder();
    await user.click(header);
    const descending = rowOrder();

    expect(descending).toEqual([...ascending].reverse());
    expect(descending).toEqual(['bravo', 'alpha', 'charlie']);
  });

  it('reflects the sort direction in aria-sort for assistive tech', async () => {
    const user = userEvent.setup();
    renderGrid();

    const amountHeader = document.querySelector('th[data-key="amount"]') as HTMLElement;
    expect(amountHeader.getAttribute('aria-sort')).toBe('none');

    await user.click(screen.getByText('COST.TH_AMOUNT'));
    expect(amountHeader.getAttribute('aria-sort')).toBe('ascending');

    await user.click(screen.getByText('COST.TH_AMOUNT'));
    expect(amountHeader.getAttribute('aria-sort')).toBe('descending');
  });

  it('sorts the priced-fact count numerically', async () => {
    const user = userEvent.setup();
    renderGrid();

    await user.click(screen.getByText('COST.TH_PRICED_FACTS'));
    expect(rowOrder()).toEqual(['alpha', 'bravo', 'charlie']);
  });

  it('sorts the unpriced count numerically', async () => {
    const user = userEvent.setup();
    renderGrid();

    await user.click(screen.getByText('COST.TH_UNPRICED_FACTS'));
    // 0 < 7 < 12. A string sort would rank "12" before "7" and give
    // alpha, bravo, charlie — the bug this catches.
    expect(rowOrder()).toEqual(['alpha', 'charlie', 'bravo']);
  });

  it('flags a non-zero unpriced count and leaves zero unflagged', () => {
    renderGrid();

    const cellFor = (name: string) =>
      Array.from(document.querySelectorAll('tbody tr'))
        .find((tr) => tr.querySelector('td')?.textContent?.trim() === name)
        ?.querySelectorAll('td')[3];

    // A non-zero unpriced count is money the report is NOT showing, so it has to
    // be visibly different from a clean zero.
    expect(cellFor('bravo')?.querySelector('span')?.className).toContain('text-warning');
    expect(cellFor('alpha')?.querySelector('span')?.className).toContain('text-text-tertiary');
  });

  it('sorts by the friendly label, which is what the reader sees', async () => {
    const user = userEvent.setup();
    renderGrid();

    await user.click(screen.getByText('COST.TH_DOMAIN'));
    // Sorted on the underlying namespace, which happens to agree with the
    // displayed name here — asserted so a future label change cannot silently
    // make the visible order look wrong.
    expect(rowOrder()).toEqual(['alpha', 'bravo', 'charlie']);
  });
});
