/**
 * The bulk move dialog: it previews up to the route's
 * dry-run limit before it confirms, holds one request id per opening so a retried
 * confirm re-presents the same bulk, and above the limit confirms without a preview.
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

import { BulkStorageTierDialog } from '../BulkStorageTierDialog';

afterEach(() => {
  cleanup();
  mockPost.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
  toastInfo.mockReset();
});

const outcome = (assetId: string, kind: 'queued' | 'refused' | 'already_in_class') => ({
  assetId,
  representationId: `${assetId}-rep`,
  outcome: kind,
  currentStorageClass: 'STANDARD',
  currentTier: 'online',
  targetStorageClass: 'GLACIER',
  targetTier: 'offline',
  reason: kind === 'refused' ? 'MANAGED_ROOT_NOT_TIERABLE' : undefined,
  warnings: [],
});

const dryRun = {
  data: {
    bulkId: null,
    requestId: 'preview',
    dryRun: true,
    items: [
      outcome('a-1', 'queued'),
      outcome('a-2', 'already_in_class'),
      outcome('a-3', 'refused'),
    ],
    summary: { queued: 1, already_in_class: 1, refused: 1 },
  },
};
const queued = (reused = false) => ({
  data: { bulkId: 'tb-1', requestId: 'r', reused, summary: { pending: 3 } },
});

describe('BulkStorageTierDialog', () => {
  it('previews the selection with dryRun, then queues it under one request id', async () => {
    mockPost.mockResolvedValueOnce(dryRun).mockResolvedValueOnce(queued());
    const onClose = vi.fn();
    render(
      <BulkStorageTierDialog
        isOpen
        onClose={onClose}
        assetIds={['a-1', 'a-2', 'a-3']}
        names={{ 'a-1': 'Interview' }}
      />
    );

    await waitFor(() => expect(screen.getByTestId('bulk-tier-summary')).toBeInTheDocument());
    const [url, previewBody] = mockPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe('assets/bulk/tier');
    expect(previewBody).toMatchObject({
      items: [{ assetId: 'a-1' }, { assetId: 'a-2' }, { assetId: 'a-3' }],
      tier: 'offline',
      includeDerived: false,
      dryRun: true,
    });
    expect(screen.getByTestId('bulk-tier-summary').textContent).toBe(
      'BULK_TIER_DIALOG.SUMMARY_QUEUED:1 · BULK_TIER_DIALOG.SUMMARY_ALREADY:1 · BULK_TIER_DIALOG.SUMMARY_REFUSED:1'
    );
    expect(screen.getByText('Interview · a-1-rep')).toBeInTheDocument();
    expect(screen.getByText(/MANAGED_ROOT_NOT_TIERABLE/)).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('tier-confirm'));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const realBody = mockPost.mock.calls[1]?.[1] as Record<string, unknown>;
    expect(realBody).toMatchObject({ tier: 'offline', dryRun: false });
    // The preview must not consume the bulk's idempotency key.
    expect(realBody.requestId).not.toBe(previewBody.requestId);
    expect(toastSuccess).toHaveBeenCalledWith('BULK_TIER_DIALOG.QUEUED_TOAST:3');
  });

  it('cannot confirm when the preview queues nothing', async () => {
    mockPost.mockResolvedValue({
      data: { ...dryRun.data, items: [outcome('a-3', 'refused')], summary: { refused: 1 } },
    });
    render(<BulkStorageTierDialog isOpen onClose={vi.fn()} assetIds={['a-3']} />);

    await waitFor(() => expect(screen.getByTestId('bulk-tier-summary')).toBeInTheDocument());
    expect(screen.getByTestId('tier-confirm')).toBeDisabled();
    // Bulk is asset-level, so the derived toggle is offered.
    expect(screen.getByTestId('tier-include-derived')).toBeInTheDocument();
  });

  it('retries a failed confirm with the same request id', async () => {
    mockPost
      .mockResolvedValueOnce(dryRun)
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValueOnce(queued(true));
    render(<BulkStorageTierDialog isOpen onClose={vi.fn()} assetIds={['a-1', 'a-2', 'a-3']} />);

    await waitFor(() => expect(screen.getByTestId('bulk-tier-summary')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('tier-confirm'));
    await waitFor(() => expect(toastError).toHaveBeenCalled());
    await userEvent.click(screen.getByTestId('tier-confirm'));
    await waitFor(() => expect(toastInfo).toHaveBeenCalledWith('BULK_TIER_DIALOG.REUSED_TOAST'));

    const first = mockPost.mock.calls[1]?.[1] as Record<string, unknown>;
    const second = mockPost.mock.calls[2]?.[1] as Record<string, unknown>;
    expect(second.requestId).toBe(first.requestId);
  });

  it('previews a selection over the dry-run limit in chunks and joins the decisions', async () => {
    // Every dry run answers one queued file per asset it was sent.
    mockPost.mockImplementation(
      async (_url: string, body: { items: { assetId: string }[]; dryRun: boolean }) =>
        body.dryRun
          ? {
              data: {
                bulkId: null,
                requestId: 'p',
                dryRun: true,
                items: body.items.map((i) => outcome(i.assetId, 'queued')),
                summary: {},
              },
            }
          : queued()
    );
    const assetIds = Array.from({ length: 1001 }, (_, i) => `a-${i}`);
    render(<BulkStorageTierDialog isOpen onClose={vi.fn()} assetIds={assetIds} />);

    await waitFor(() => expect(screen.getByTestId('bulk-tier-summary')).toBeInTheDocument());
    const dryRuns = mockPost.mock.calls.map((c) => c[1] as { items: unknown[]; requestId: string });
    expect(dryRuns.map((b) => b.items.length)).toEqual([500, 500, 1]);
    // Each chunk is its own preview, never the bulk's idempotency key.
    expect(new Set(dryRuns.map((b) => b.requestId)).size).toBe(3);
    expect(screen.getByTestId('bulk-tier-summary').textContent).toContain(
      'BULK_TIER_DIALOG.SUMMARY_QUEUED:1001'
    );
    // 1,001 files decided, 200 rendered, the rest counted.
    expect(screen.getAllByText(/Will move|OUTCOME_QUEUED/)).toHaveLength(200);
    expect(screen.getByTestId('bulk-tier-more-rows').textContent).toBe(
      'BULK_TIER_DIALOG.MORE_ROWS:801'
    );

    await userEvent.click(screen.getByTestId('tier-confirm'));

    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(4));
    const real = mockPost.mock.calls[3]?.[1] as { items: unknown[]; dryRun: boolean };
    expect(real.dryRun).toBe(false);
    expect(real.items).toHaveLength(1001);
  });

  it('sends nothing for more assets than one bulk takes', () => {
    const assetIds = Array.from({ length: 10_001 }, (_, i) => `a-${i}`);
    render(<BulkStorageTierDialog isOpen onClose={vi.fn()} assetIds={assetIds} />);

    expect(screen.getByTestId('bulk-tier-too-many').textContent).toBe(
      'BULK_TIER_DIALOG.TOO_MANY:10001'
    );
    expect(screen.getByTestId('tier-confirm')).toBeDisabled();
    expect(mockPost).not.toHaveBeenCalled();
  });
});
