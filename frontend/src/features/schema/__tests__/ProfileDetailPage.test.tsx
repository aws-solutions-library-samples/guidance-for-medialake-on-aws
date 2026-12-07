/**
 * ProfileDetailPage: the axis is shown by its display name, and a refused mount write says
 * why in words a reader can act on.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';

import { ApiError } from '@/shared/api';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const toastError = vi.fn();
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { success: vi.fn(), error: (m: string) => toastError(m) } };
});
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="#back">{children}</a>,
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/components/ui/data-grid', () => ({
  DataGrid: () => null,
  useDataGrid: () => ({}),
}));
vi.mock('@/shared/components/modals', () => ({ ConfirmationModal: () => null }));
vi.mock('../components/AddMountDialog', () => ({
  AddMountDialog: ({ onSubmit }: { onSubmit: (input: unknown) => void }) => (
    <button type="button" onClick={() => onSubmit({ blockId: 'blk-1' })}>
      submit-mount
    </button>
  ),
}));

const PROFILE = {
  profileId: 'prf-video',
  displayName: 'video',
  axisId: 'axs-00000000-0000-0000-0000-00000000ed1a',
  axisValue: 'video',
  assignment: 'derived',
  origin: 'system',
  ownerTenantId: null,
  revision: 3,
  mounts: [],
};

let mountError: unknown = null;
let axes: Array<{ axisId: string; displayName: string }> | undefined;

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>();
  return {
    ...actual,
    useSchemaProfile: () => ({ data: PROFILE, isLoading: false, error: null, refetch: vi.fn() }),
    useSchemaAxes: () => ({ data: axes }),
    useSchemaBlocksInfinite: () => ({ data: { pages: [] } }),
    useCreateMount: () => ({
      isPending: false,
      mutate: (_input: unknown, callbacks: { onError?: (e: unknown) => void }) =>
        callbacks.onError?.(mountError),
    }),
    useDeleteMount: () => ({ isPending: false, mutate: vi.fn() }),
  };
});

import { ProfileDetailPage } from '../ProfileDetailPage';

beforeEach(() => {
  toastError.mockReset();
  mountError = null;
  axes = [{ axisId: PROFILE.axisId, displayName: 'Media type' }];
});

describe('ProfileDetailPage axis binding', () => {
  it('shows the axis display name with its value, and the raw id only as secondary detail', () => {
    render(<ProfileDetailPage profileId="prf-video" />);
    expect(
      screen.getByText('PROFILES.AXIS_DISPLAY {"axis":"Media type","value":"video"}')
    ).toBeInTheDocument();
    expect(
      screen.getByText(`PROFILES.AXIS_ID_HINT {"axisId":"${PROFILE.axisId}"}`)
    ).toBeInTheDocument();
  });

  it('falls back to the id when the axis cannot be resolved, without repeating it', () => {
    axes = [];
    render(<ProfileDetailPage profileId="prf-video" />);
    expect(
      screen.getByText(`PROFILES.AXIS_DISPLAY {"axis":"${PROFILE.axisId}","value":"video"}`)
    ).toBeInTheDocument();
    expect(screen.queryByText(/PROFILES.AXIS_ID_HINT/)).not.toBeInTheDocument();
  });

  it('keeps the full title in the heading', () => {
    render(<ProfileDetailPage profileId="prf-video" />);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^video$/);
  });
});

describe('ProfileDetailPage refused mount writes', () => {
  it('explains a stale ETag (412) as a reload, not as the raw server message', async () => {
    mountError = new ApiError({
      status: 412,
      error: { code: 'SCHEMA-060', message: 'raw' } as never,
    });
    render(<ProfileDetailPage profileId="prf-video" />);
    await userEvent.click(screen.getByText('submit-mount'));
    expect(toastError).toHaveBeenCalledWith('PROFILES.STALE');
  });

  it('explains a missing precondition (428)', async () => {
    mountError = new ApiError({
      status: 428,
      error: { code: 'SCHEMA-061', message: 'raw' } as never,
    });
    render(<ProfileDetailPage profileId="prf-video" />);
    await userEvent.click(screen.getByText('submit-mount'));
    expect(toastError).toHaveBeenCalledWith('PROFILES.PRECONDITION_REQUIRED');
  });

  it('keeps the server message for other refusals, which name their cause', async () => {
    mountError = new ApiError({
      status: 422,
      error: { code: 'SCHEMA-057', message: 'declare cardinality' } as never,
    });
    render(<ProfileDetailPage profileId="prf-video" />);
    await userEvent.click(screen.getByText('submit-mount'));
    expect(toastError).toHaveBeenCalledWith('declare cardinality');
  });
});
