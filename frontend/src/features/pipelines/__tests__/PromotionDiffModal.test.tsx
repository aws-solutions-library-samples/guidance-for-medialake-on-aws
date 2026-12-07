/**
 * PromotionDiffModal — Unit Tests
 *
 * Validates: the modal RENDERS the server-composed preview (guard banner
 * green/blocking, ADDED/MODIFIED/REMOVED badges, overrides table, blast
 * radius) and that the Promote action is disabled when the server guard
 * blocks — the client never computes the decision.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { PromotionDiffModal } from '../components/PromotionDiffModal';
import type { EnvironmentAlias, PromotionPreview } from '../types';

// Mocks

const mockUsePromotionPreview = vi.fn();
const mockMutate = vi.fn();

vi.mock('../api/promotion', () => ({
  usePromotionPreview: (...args: unknown[]) => mockUsePromotionPreview(...args),
  usePromoteAlias: () => ({ mutate: mockMutate, isPending: false }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Dialog uses RAC overlays; replace with a plain container for unit tests.
vi.mock('@/shared/components/ui/primitives', async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    '@/shared/components/ui/primitives'
  );
  return {
    ...actual,
    Dialog: ({ isOpen, children }: { isOpen: boolean; children: React.ReactNode }) =>
      isOpen ? <div role="dialog">{children}</div> : null,
  };
});

// Fixtures

const targetAlias: EnvironmentAlias = {
  alias: 'production',
  version: 1,
  environment: 'production',
  versionsBehind: 2,
};

function makePreview(overrides?: Partial<PromotionPreview>): PromotionPreview {
  return {
    pipelineId: 'pipe-1',
    targetEnvironment: 'production',
    targetAlias: 'production',
    currentVersion: 1,
    candidateVersion: 3,
    sourceEnvironment: 'staging',
    guard: {
      allowed: true,
      code: null,
      reason: 'Promotion from staging to production is allowed',
      sourceEnvironment: 'staging',
      targetEnvironment: 'production',
      promotionSources: ['staging'],
    },
    definitionDiff: {
      nodes: { added: ['node-c'], modified: ['node-b'], removed: ['node-a'] },
      edges: { added: [], modified: [], removed: [] },
      settings: { changed: {} },
    },
    variableOverrides: [
      {
        name: 'bucket',
        before: 'media-staging',
        beforeLayer: 'override',
        after: 'media-prod',
        afterLayer: 'override',
        changed: true,
      },
    ],
    blastRadius: {
      active: true,
      status: 'deployed',
      triggerCount: 1,
      lambdaCount: 2,
      bufferedEventCount: null,
    },
    ...overrides,
  };
}

function renderModal(preview: PromotionPreview | undefined, opts?: { isLoading?: boolean }) {
  mockUsePromotionPreview.mockReturnValue({
    data: preview,
    isLoading: opts?.isLoading ?? false,
    isError: false,
  });
  return render(
    <PromotionDiffModal isOpen onClose={vi.fn()} pipelineId="pipe-1" targetAlias={targetAlias} />
  );
}

// Tests

describe('PromotionDiffModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders the green guard banner when the server allows', () => {
    renderModal(makePreview());
    expect(screen.getByText('PIPELINES.PROMOTION.GUARD_SATISFIED')).toBeInTheDocument();
    expect(screen.getByText('Promotion from staging to production is allowed')).toBeInTheDocument();
  });

  it('renders the blocking explanation and disables Promote when blocked', () => {
    renderModal(
      makePreview({
        guard: {
          allowed: false,
          code: 'ENV_002',
          reason: 'Promotion from development to production not allowed',
          sourceEnvironment: 'development',
          targetEnvironment: 'production',
          promotionSources: ['staging'],
        },
      })
    );
    expect(screen.getByText('PIPELINES.PROMOTION.GUARD_BLOCKED')).toBeInTheDocument();
    expect(
      screen.getByText('PIPELINES.PROMOTION.ALLOWED_SOURCES:{"sources":"staging"}')
    ).toBeInTheDocument();

    // The promote action is disabled — and even if pressed, no mutation fires.
    const promote = screen.getByRole('button', {
      name: 'PIPELINES.PROMOTION.PROMOTE_ACTION',
    });
    expect(promote).toBeDisabled();
    fireEvent.click(promote);
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('renders definition changes as ADDED / MODIFIED / REMOVED badges', () => {
    renderModal(makePreview());
    expect(screen.getByText('PIPELINES.PROMOTION.ADDED')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.PROMOTION.MODIFIED')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.PROMOTION.REMOVED')).toBeInTheDocument();
    expect(screen.getByText('node-c')).toBeInTheDocument();
    expect(screen.getByText('node-b')).toBeInTheDocument();
    expect(screen.getByText('node-a')).toBeInTheDocument();
  });

  it('says when a side was recorded without its graph instead of listing nothing', () => {
    renderModal(makePreview({ definitionDiff: { graph: 'not_recorded', side: 'old' } }));
    expect(screen.getByText('PIPELINES.PROMOTION.DEFINITION_NOT_RECORDED')).toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.PROMOTION.NO_DEFINITION_CHANGES')).toBeNull();
  });

  it('renders the overrides before/after table', () => {
    renderModal(makePreview());
    expect(screen.getByText('bucket')).toBeInTheDocument();
    expect(screen.getByText('media-staging')).toBeInTheDocument();
    expect(screen.getByText('media-prod')).toBeInTheDocument();
  });

  it('renders blast-radius facts', () => {
    renderModal(makePreview());
    expect(screen.getByText('PIPELINES.PROMOTION.PIPELINE_ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.PROMOTION.TRIGGER_COUNT:{"count":1}')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.PROMOTION.LAMBDA_COUNT:{"count":2}')).toBeInTheDocument();
  });

  it('promotes via the alias-move operation when allowed', () => {
    renderModal(makePreview());
    const promote = screen.getByRole('button', {
      name: 'PIPELINES.PROMOTION.PROMOTE_ACTION',
    });
    expect(promote).toBeEnabled();
    fireEvent.click(promote);
    expect(mockMutate).toHaveBeenCalledTimes(1);
    expect(mockMutate.mock.calls[0][0]).toEqual({
      pipelineId: 'pipe-1',
      alias: 'production',
      version: 3,
      environment: 'production',
    });
  });
});
