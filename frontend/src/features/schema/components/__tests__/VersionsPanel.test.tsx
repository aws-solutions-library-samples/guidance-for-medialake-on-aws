/**
 * Versions: one row per major with its live version, history on expand, deprecate and
 * archive; archiving the last live major needs the namespace typed in.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const { archive, deprecate } = vi.hoisted(() => ({ archive: vi.fn(), deprecate: vi.fn() }));
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    SCHEMA_ERRORS: actual.SCHEMA_ERRORS,
    schemaErrorCode: actual.schemaErrorCode,
    schemaErrorMessage: actual.schemaErrorMessage,
    useArchiveBlockVersion: () => ({ mutate: archive, isPending: false }),
    useDeprecateBlockVersion: () => ({ mutate: deprecate, isPending: false }),
    useBlockImpact: () => ({
      isLoading: false,
      data: {
        liveVersions: [],
        extensions: [{ blockId: 'blk-x', namespace: 'acme.credits' }],
        variantLanes: [],
      },
    }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { ApiError } from '@/shared/api';
import { VersionsPanel } from '../VersionsPanel';
import { groupByMajor } from '../../versions';
import type { BlockVersion, SchemaBlock } from '../../types';

const BLOCK = { blockId: 'blk-1', namespace: 'entity.person' } as SchemaBlock;
const row = (version: string, status: string) => {
  const [major, minor, patch] = version.split('.').map(Number);
  return {
    blockId: 'blk-1',
    version,
    major,
    minor,
    patch,
    status,
    fields: [],
  } as unknown as BlockVersion;
};

beforeEach(() => {
  archive.mockReset();
  deprecate.mockReset();
});

describe('groupByMajor', () => {
  it('keeps each major live row on top and superseded rows as history', () => {
    const rows = groupByMajor([
      row('1.0.0', 'superseded'),
      row('1.1.0', 'deprecated'),
      row('2.0.0', 'active'),
    ]);
    expect(rows.map((r) => [r.major, r.current.version, r.history.length])).toEqual([
      [2, '2.0.0', 0],
      [1, '1.1.0', 1],
    ]);
  });
});

describe('VersionsPanel', () => {
  it('shows history on expand and deprecates the active major', async () => {
    render(
      <VersionsPanel
        block={BLOCK}
        versions={[row('1.0.0', 'superseded'), row('1.1.0', 'active')]}
        isLoading={false}
        canDeprecate
        canArchive
      />
    );
    expect(screen.queryByText('MAJORS.VERSION_LABEL {"version":"1.0.0"}')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'MAJORS.SHOW_HISTORY {"major":1}' }));
    expect(screen.getByText('MAJORS.VERSION_LABEL {"version":"1.0.0"}')).toBeInTheDocument();
    await userEvent.click(screen.getByText('MAJORS.DEPRECATE_MAJOR {"major":1}'));
    expect(deprecate.mock.calls[0][0]).toEqual({ major: 1 });
  });

  it('archiving the last live major shows the impact and needs the namespace typed', async () => {
    render(
      <VersionsPanel
        block={BLOCK}
        versions={[row('1.0.0', 'deprecated')]}
        isLoading={false}
        canDeprecate
        canArchive
      />
    );
    await userEvent.click(screen.getByText('MAJORS.ARCHIVE_MAJOR {"major":1}'));
    const dialog = screen.getByRole('dialog');
    expect(
      within(dialog).getByText('MAJORS.IMPACT_EXTENSION {"namespace":"acme.credits"}')
    ).toBeInTheDocument();
    const confirm = within(dialog).getByText('MAJORS.ARCHIVE').closest('button')!;
    expect(confirm).toBeDisabled();
    await userEvent.type(within(dialog).getByRole('textbox'), 'entity.person');
    await userEvent.click(confirm);
    expect(archive.mock.calls[0][0]).toEqual({ major: 1, confirm: true });
  });

  it('turns on the typed confirm when the server says it is the last live major', async () => {
    archive.mockImplementation((_input, { onError }) =>
      onError(
        new ApiError({
          status: 409,
          error: { code: 'SCHEMA-073', message: 'last live major' },
        } as never)
      )
    );
    render(
      <VersionsPanel
        block={BLOCK}
        versions={[row('1.0.0', 'deprecated'), row('2.0.0', 'active')]}
        isLoading={false}
        canDeprecate
        canArchive
      />
    );
    await userEvent.click(screen.getByText('MAJORS.ARCHIVE_MAJOR {"major":1}'));
    const dialog = screen.getByRole('dialog');
    await userEvent.click(within(dialog).getByText('MAJORS.ARCHIVE'));
    expect(archive.mock.calls[0][0]).toEqual({ major: 1, confirm: false });
    expect(within(dialog).getByRole('alert')).toHaveTextContent('last live major (SCHEMA-073)');
    expect(within(dialog).getByRole('textbox')).toBeInTheDocument();
  });

  it('a reader sees versions and no lifecycle actions', () => {
    render(
      <VersionsPanel
        block={BLOCK}
        versions={[row('1.0.0', 'deprecated'), row('2.0.0', 'active')]}
        isLoading={false}
        canDeprecate={false}
        canArchive={false}
      />
    );
    expect(screen.queryByText(/MAJORS.DEPRECATE_MAJOR/)).not.toBeInTheDocument();
    expect(screen.queryByText(/MAJORS.ARCHIVE_MAJOR/)).not.toBeInTheDocument();
  });
});
