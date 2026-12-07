/**
 * Friendly names and the usable-version column.
 *
 * * The Add-mount block picker leads with the block's display name and keeps the namespace
 *   as the secondary line, and typing the namespace still finds the block.
 * * The Blocks list version column shows `resolvableMajor`, and names the state where no
 *   major can be mounted instead of reporting the latest (archived) one as usable.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const BLOCKS = [
  {
    blockId: 'blk-tech',
    namespace: 'tech.video',
    displayName: 'Technical metadata',
    plane: 'asset',
    status: 'active',
    latestMajor: 2,
    resolvableMajor: 2,
  },
  {
    blockId: 'blk-gone',
    namespace: 'legacy.only',
    displayName: 'Archived only',
    plane: 'asset',
    status: 'active',
    latestMajor: 1,
    resolvableMajor: null,
  },
];

vi.mock('../../api', () => ({
  useSchemaBlocksInfinite: () => ({ data: { pages: [{ data: { items: BLOCKS } }] } }),
  useBlockVersions: () => ({ data: [], isLoading: false }),
}));

import { AddMountDialog } from '../AddMountDialog';
import { buildBlockColumns } from '../blocks-columns';
import type { SchemaBlock } from '../../types';

describe('AddMountDialog block picker', () => {
  it('shows the display name first, the namespace second, and hides unmountable blocks', async () => {
    const user = userEvent.setup();
    render(<AddMountDialog isOpen onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />);

    await user.click(screen.getByRole('combobox', { name: 'MOUNTS.FIELD_BLOCK' }));
    const listbox = await screen.findByRole('listbox');
    const option = within(listbox).getByRole('option');
    const lines = option.querySelectorAll('span > span');
    expect(lines[0]).toHaveTextContent('Technical metadata');
    expect(lines[1]).toHaveTextContent('tech.video · BLOCKS.PLANE_ASSET');
    // `resolvableMajor: null` — nothing a mount could pin.
    expect(within(listbox).queryByText('Archived only')).not.toBeInTheDocument();
  });

  it('still finds a block by its namespace', async () => {
    const user = userEvent.setup();
    render(<AddMountDialog isOpen onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />);

    await user.type(screen.getByRole('combobox', { name: 'MOUNTS.FIELD_BLOCK' }), 'tech.vid');
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getByText('Technical metadata')).toBeInTheDocument();
  });
});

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
