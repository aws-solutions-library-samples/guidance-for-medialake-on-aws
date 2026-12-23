/**
 * The usable-version column.
 *
 * The Blocks list version column shows `resolvableMajor`, and names the state where no
 * major is usable instead of reporting the latest (archived) one as usable.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

import { buildBlockColumns } from '../blocks-columns';
import type { SchemaBlock } from '../../types';

describe('blocks version column', () => {
  const t = (key: string, options?: Record<string, unknown>) =>
    options ? `${key} ${JSON.stringify(options)}` : key;
  const column = buildBlockColumns(t).find((c) => c.id === 'latestMajor')!;
  const renderCell = (block: Partial<SchemaBlock>) => {
    const cell = column.cell as (ctx: { row: { original: SchemaBlock } }) => React.ReactNode;
    return render(<>{cell({ row: { original: block as SchemaBlock } })}</>);
  };

  it('says "No usable version" when no major is active or deprecated', () => {
    renderCell({ latestMajor: 1, resolvableMajor: null, status: 'active' });
    expect(screen.getByText('BLOCKS.NO_USABLE_VERSION')).toBeInTheDocument();
    expect(screen.queryByText(/BLOCKS.MAJOR_LABEL/)).not.toBeInTheDocument();
  });

  it('shows the resolvable major, with the latest as a second line when they differ', () => {
    renderCell({ latestMajor: 3, resolvableMajor: 2, status: 'active' });
    expect(screen.getByText('BLOCKS.MAJOR_LABEL {"major":2}')).toBeInTheDocument();
    expect(screen.getByText('BLOCKS.LATEST_MAJOR_HINT {"major":3}')).toBeInTheDocument();
  });

  it('shows one line when the latest major is the usable one', () => {
    renderCell({ latestMajor: 2, resolvableMajor: 2, status: 'active' });
    expect(screen.getByText('BLOCKS.MAJOR_LABEL {"major":2}')).toBeInTheDocument();
    expect(screen.queryByText(/LATEST_MAJOR_HINT/)).not.toBeInTheDocument();
  });

  it('declares the server sort keys on the sortable block columns', () => {
    const sortFields = Object.fromEntries(
      buildBlockColumns(t)
        .filter((c) => c.meta?.sortField)
        .map((c) => [c.id, c.meta?.sortField])
    );
    expect(sortFields).toEqual({
      namespace: 'namespace',
      displayName: 'displayName',
      latestMajor: 'latestMajor',
      status: 'status',
    });
  });
});
