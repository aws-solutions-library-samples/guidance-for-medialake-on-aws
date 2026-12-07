/**
 * The storage tiering dialogs: the move dialog previews
 * before it confirms, the retrieve dialog offers only the speeds the class allows.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '@/test/utils';

const mockPost = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: vi.fn(),
      post: (url: string, body: unknown) => mockPost(url, body),
    },
  };
});
const toastSuccess = vi.fn();
const toastError = vi.fn();
const toastInfo = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: {
    success: (...a: unknown[]) => toastSuccess(...a),
    error: (...a: unknown[]) => toastError(...a),
    info: (...a: unknown[]) => toastInfo(...a),
  },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && 'count' in opts ? `${key}:${opts.count}` : key,
    i18n: { language: 'en' },
  }),
}));

import { StorageTierDialog } from '../StorageTierDialog';
import { RetrieveDialog } from '../RetrieveDialog';
import type { RepresentationStorage } from '../../../../api/storageTiering';

afterEach(() => {
  cleanup();
  mockPost.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
  toastInfo.mockReset();
});

const preview = (outcome: 'queued' | 'refused', dryRun: boolean) => ({
  data: {
    assetId: 'a-1',
    targetStorageClass: 'DEEP_ARCHIVE',
    dryRun,
    items: [
      {
        assetId: 'a-1',
        representationId: 'rep-1',
        outcome,
        currentStorageClass: 'STANDARD',
        currentTier: 'online',
        targetStorageClass: 'DEEP_ARCHIVE',
        targetTier: 'offline',
        direction: 'colder',
        reason: outcome === 'refused' ? 'TIERING_NOT_ENABLED' : undefined,
        warnings: [{ code: 'MINIMUM_STORAGE_DURATION', message: '180 days minimum', days: 180 }],
      },
    ],
    summary: { [outcome]: 1 },
  },
});

describe('StorageTierDialog', () => {
  it('previews with dryRun before anything is queued, then sends the real request', async () => {
    mockPost
      .mockResolvedValueOnce(preview('queued', true))
      .mockResolvedValueOnce(preview('queued', false));
    const onClose = vi.fn();
    render(
      <StorageTierDialog
        isOpen
        onClose={onClose}
        assetId="a-1"
        representationId="rep-1"
        subjectName="Original"
      />
    );

    await waitFor(() => expect(screen.getByTestId('tier-preview-rep-1')).toBeInTheDocument());
    expect(mockPost).toHaveBeenCalledWith('assets/a-1/representations/rep-1/tier', {
      tier: 'offline',
      includeDerived: false,
      dryRun: true,
    });
    expect(screen.getByText('180 days minimum')).toBeInTheDocument();
    expect(screen.getByText('STANDARD → DEEP_ARCHIVE')).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('tier-confirm'));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockPost).toHaveBeenLastCalledWith('assets/a-1/representations/rep-1/tier', {
      tier: 'offline',
      includeDerived: false,
      dryRun: false,
    });
    expect(toastSuccess).toHaveBeenCalled();
  });

  it('cannot confirm a preview with nothing to queue', async () => {
    mockPost.mockResolvedValue(preview('refused', true));
    render(<StorageTierDialog isOpen onClose={vi.fn()} assetId="a-1" subjectName="Asset" />);

    await waitFor(() => expect(screen.getByTestId('tier-preview-rep-1')).toBeInTheDocument());
    expect(screen.getByText(/TIERING_NOT_ENABLED/)).toBeInTheDocument();
    expect(screen.getByTestId('tier-confirm')).toBeDisabled();
    // Asset-level: the derived toggle is offered and the call goes to the asset route.
    expect(screen.getByTestId('tier-include-derived')).toBeInTheDocument();
    expect(mockPost).toHaveBeenCalledWith(
      'assets/a-1/tier',
      expect.objectContaining({ dryRun: true })
    );
  });
});

const offlineRep: RepresentationStorage = {
  representationId: 'rep-1',
  purposes: ['source/original'],
  storageClass: 'DEEP_ARCHIVE',
  storageTier: 'offline',
  readability: 'offline',
  retrievalOptions: [
    { retrievalTier: 'Standard', waitMinutes: { low: 60, high: 720 }, takesDays: true },
    { retrievalTier: 'Bulk', waitMinutes: { low: 60, high: 2880 }, takesDays: true },
  ],
  locations: [],
};

describe('RetrieveDialog', () => {
  it('offers only the speeds the class allows and sends the chosen speed and days', async () => {
    mockPost.mockResolvedValue({
      data: {
        assetId: 'a-1',
        representationId: 'rep-1',
        status: 'requested',
        requestId: 'tr-1',
        retrievalTier: 'Bulk',
        days: 3,
        estimatedWaitMinutes: { low: 60, high: 2880 },
      },
    });
    const onClose = vi.fn();
    render(
      <RetrieveDialog
        isOpen
        onClose={onClose}
        assetId="a-1"
        representation={offlineRep}
        subjectName="Original"
      />
    );

    expect(screen.queryByTestId('retrieve-speed-Expedited')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('retrieve-speed-Bulk'));
    const days = screen.getByTestId('retrieve-days');
    await userEvent.clear(days);
    await userEvent.type(days, '3');
    await userEvent.click(screen.getByTestId('retrieve-confirm'));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockPost).toHaveBeenCalledWith('assets/a-1/representations/rep-1/retrieve', {
      retrievalTier: 'Bulk',
      days: 3,
    });
    expect(toastSuccess).toHaveBeenCalled();
  });

  it('asks for no duration on an Intelligent-Tiering archive tier', async () => {
    mockPost.mockResolvedValue({
      data: { assetId: 'a-1', representationId: 'rep-1', status: 'requested', requestId: 'tr-2' },
    });
    const it_rep: RepresentationStorage = {
      ...offlineRep,
      storageClass: 'INTELLIGENT_TIERING',
      accessTier: 'ARCHIVE_ACCESS',
      retrievalOptions: [
        { retrievalTier: 'Standard', waitMinutes: { low: 180, high: 300 }, takesDays: false },
      ],
    };
    render(
      <RetrieveDialog
        isOpen
        onClose={vi.fn()}
        assetId="a-1"
        representation={it_rep}
        subjectName="x"
      />
    );
    expect(screen.queryByTestId('retrieve-days')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('retrieve-confirm'));
    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    expect(mockPost.mock.calls[0][1]).toEqual({ retrievalTier: 'Standard' });
  });
});
