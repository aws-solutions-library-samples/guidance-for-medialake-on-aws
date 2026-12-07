/**
 * pipeline-columns — Unit Tests.
 *
 * Pins the column contract the hand-rolled table used to express as per-`<td>`
 * Tailwind classes: which column is left-aligned, which are centred, and which
 * can be sorted at all.
 *
 * SERVER MODE: sortability is derived from `meta.sortField`, so these also pin
 * WHICH columns claim a backend sort field. The endpoint allowlists four and
 * silently clamps anything else to `updated_at`, so a column claiming a field the
 * backend does not support would show an active sort over unrelated ordering.
 */

import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { buildPipelineColumns, type PipelineColumnOptions } from '../pipeline-columns';
import type { DataGridColumnMeta } from '@/shared/components/ui/data-grid';
import type { Pipeline } from '../../types';

function options(over: Partial<PipelineColumnOptions> = {}): PipelineColumnOptions {
  return {
    t: (key: string) => key,
    currencyByRef: undefined,
    resolveUser: (id) => id ?? '—',
    resolveTeam: (id) => id ?? '—',
    onTagPress: vi.fn(),
    canPromote: false,
    onPromote: vi.fn(),
    renderActions: () => null,
    ...over,
  };
}

const metaOf = (col: { meta?: DataGridColumnMeta }) => col.meta ?? {};

describe('buildPipelineColumns', () => {
  it('produces the expected columns in order, including an actions column', () => {
    expect(buildPipelineColumns(options()).map((c) => c.id)).toEqual([
      'name',
      'status',
      'active',
      'createdAt',
      'updatedAt',
      'triggerTypes',
      'triggerCount',
      'nodeCount',
      'currentVersion',
      'createdBy',
      'ownerId',
      'sourceTemplateId',
      'templateVersion',
      '__actions',
    ]);
  });

  it('claims a server sort field for exactly the six the endpoint allows', () => {
    const withSort = buildPipelineColumns(options())
      .filter((c) => metaOf(c).sortField)
      .map((c) => [c.id, metaOf(c).sortField]);

    expect(withSort).toEqual([
      ['name', 'name'],
      ['status', 'status'],
      ['active', 'active'],
      ['createdAt', 'created_at'],
      ['updatedAt', 'updated_at'],
      ['triggerTypes', 'trigger_types'],
    ]);
  });

  it('gives every sortable column an accessor, which the sort affordance needs', () => {
    // `enableSorting` is not sufficient: TanStack's `getCanSort()` ALSO requires the
    // column to have an accessor, so a display column that declares `sortField`
    // renders a header with no sort control and no error — the sort is simply
    // unreachable. Triggers shipped that way once.
    const missingAccessor = buildPipelineColumns(options())
      .filter((c) => metaOf(c).sortField)
      .filter((c) => !('accessorKey' in c) && !('accessorFn' in c))
      .map((c) => c.id);

    expect(missingAccessor).toEqual([]);
  });

  it('offers no sort on the columns the API cannot order by', () => {
    // Everything else omits `sortField`, which is how server mode expresses
    // "unsortable" — the endpoint would clamp the request to updated_at and the
    // header would claim a sort the rows do not have.
    const unsortable = buildPipelineColumns(options())
      .filter((c) => !metaOf(c).sortField)
      .map((c) => c.id);

    expect(unsortable).toEqual([
      'triggerCount',
      'nodeCount',
      'currentVersion',
      'createdBy',
      'ownerId',
      'sourceTemplateId',
      'templateVersion',
      '__actions',
    ]);
  });

  /**
   * Name is the row's identity and its cell is multi-line (description, tags,
   * scope badges, environment chips), so it stays left-aligned while every
   * single-value column centres under its header.
   */
  it('leaves the name column left-aligned and centres every other column', () => {
    const cols = buildPipelineColumns(options());
    const byId = new Map(cols.map((c) => [c.id, c]));

    expect(metaOf(byId.get('name')!).align).toBeUndefined();
    for (const id of [
      'status',
      'active',
      'createdAt',
      'updatedAt',
      'triggerTypes',
      'triggerCount',
      'nodeCount',
      'currentVersion',
      'createdBy',
      'ownerId',
      'sourceTemplateId',
      'templateVersion',
      '__actions',
    ]) {
      expect(metaOf(byId.get(id)!).align).toBe('center');
    }
  });

  it('keeps the row identity locked in the Columns control', () => {
    const name = buildPipelineColumns(options()).find((column) => column.id === 'name')!;
    expect(name.enableHiding).toBe(false);
  });

  it('gives the actions column an accessible label and keeps it always visible', () => {
    const actions = buildPipelineColumns(options()).find((c) => c.id === '__actions')!;
    expect(metaOf(actions).ariaLabel).toBe('common:LABELS.ACTIONS');
    expect(actions.enableSorting).toBe(false);
    expect(actions.enableHiding).toBe(false);
  });

  /**
   * Template version is derived from the page's bulk currency answer, not from
   * the row, so there is nothing on the row to order by — offering the sort
   * affordance would sort nothing. Every OTHER unsortable column simply omits
   * `sortField`, which is how server mode expresses it.
   */
  it('disables sorting only where there is no row value to sort on', () => {
    const cols = buildPipelineColumns(options());
    const unsortable = cols.filter((c) => c.enableSorting === false).map((c) => c.id);
    expect(unsortable).toEqual(['templateVersion', '__actions']);
  });

  /** Sorting Active must follow the boolean, not the localized Yes/No text. */
  it('sorts Active on the underlying boolean rather than its rendered label', () => {
    const active = buildPipelineColumns(options()).find((c) => c.id === 'active')!;
    const accessor = (active as { accessorFn?: (row: unknown) => unknown }).accessorFn;
    expect(accessor).toBeTypeOf('function');
    expect(accessor!({ active: true })).toBe(true);
    expect(accessor!({ active: false })).toBe(false);
  });

  it('allocates room for buffered counts and two-line template updates from the name track', () => {
    const byId = new Map(buildPipelineColumns(options()).map((column) => [column.id, column]));

    expect(metaOf(byId.get('name')!).width).toBe('minmax(10rem, 1fr)');
    expect(metaOf(byId.get('active')!).width).toBe(136);
    expect(metaOf(byId.get('templateVersion')!).width).toBe(184);
  });

  it('renders friendly principal names while keeping raw ids available on hover', () => {
    const columns = buildPipelineColumns(
      options({
        resolveUser: (id) =>
          id === 'usr-alice' ? 'Alice Example' : id === 'usr-bob' ? 'Bob Example' : (id ?? '—'),
      })
    );
    const pipeline = { createdBy: 'usr-alice', ownerId: 'usr-bob' } as Pipeline;

    for (const id of ['createdBy', 'ownerId']) {
      const cell = columns.find((column) => column.id === id)!.cell as (context: {
        row: { original: Pipeline };
      }) => ReactNode;
      render(<>{cell({ row: { original: pipeline } })}</>);
    }

    expect(screen.getByText('Alice Example')).toHaveAttribute('title', 'usr-alice');
    expect(screen.getByText('Bob Example')).toHaveAttribute('title', 'usr-bob');
    expect(screen.queryByText('usr-alice')).toBeNull();
  });
});
