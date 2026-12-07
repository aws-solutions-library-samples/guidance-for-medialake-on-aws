/**
 * PresetDeleteDialog — the usage count.
 *
 * The original requirement was written as "usage count consulted on delete/deprecate, mirroring
 * `count_pipeline_usage` for node definitions". That mirror stopped being right when
 * delete became a tombstone: deleting a node definition breaks every deployed pipeline
 * pinning it, which is why THAT count blocks. Deleting a preset breaks nothing — the
 * pipeline keeps its resolved configuration and the tombstone lets provenance still name
 * it. So the count here informs and never gates, and these tests pin that distinction
 * along with the one wrong answer it must never give.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

const mockT = (key: string, options?: Record<string, unknown>) =>
  key
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const usageQuery = vi.fn();
vi.mock('../usePresetUsage', () => ({
  usePresetUsage: (...args: unknown[]) => usageQuery(...args),
}));

import { PresetDeleteDialog } from '../PresetDeleteDialog';

function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: '',
    icon: '',
    origin: 'tenant',
    ownerTenantId: 't-1',
    tags: [],
    partial: false,
    configuration: {},
    revision: 1,
    latestVersion: null,
    copiedFrom: null,
    deprecated: false,
    createdBy: 'user-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

function setup({
  usage = { count: 0, atLeast: false, isLoading: false, isError: false },
  onConfirm = vi.fn(),
  isPending = false,
}: {
  usage?: { count: number; atLeast: boolean; isLoading: boolean; isError: boolean };
  onConfirm?: () => void;
  isPending?: boolean;
} = {}) {
  usageQuery.mockReturnValue(usage);
  render(
    <PresetDeleteDialog
      isOpen
      onClose={vi.fn()}
      preset={preset()}
      onConfirm={onConfirm}
      isPending={isPending}
    />
  );
  return onConfirm;
}

beforeEach(() => vi.clearAllMocks());

describe('usage count', () => {
  it('states how many pipelines were configured from the preset', () => {
    setup({ usage: { count: 12, atLeast: false, isLoading: false, isError: false } });

    expect(screen.getByTestId('preset-delete-usage')).toHaveTextContent(
      'PRESETS.MANAGEMENT.DELETE_USAGE'
    );
  });

  it('says "at least" when the page cap was hit', () => {
    setup({ usage: { count: 50, atLeast: true, isLoading: false, isError: false } });

    // An exact-sounding number that is really a floor is worse than an explicit floor.
    expect(screen.getByTestId('preset-delete-usage')).toHaveTextContent(
      'PRESETS.MANAGEMENT.DELETE_USAGE_AT_LEAST'
    );
  });

  it('says nothing when nothing uses the preset', () => {
    setup();
    // A "0 pipelines" line is noise in the common case, and the generic message above
    // it already describes the consequence correctly.
    expect(screen.queryByTestId('preset-delete-usage')).not.toBeInTheDocument();
  });

  it('says nothing while the count is still loading', () => {
    setup({ usage: { count: 0, atLeast: false, isLoading: true, isError: false } });
    expect(screen.queryByTestId('preset-delete-usage')).not.toBeInTheDocument();
  });

  it('says nothing when the count could not be read', () => {
    setup({ usage: { count: 0, atLeast: false, isLoading: false, isError: true } });

    // Never "0 pipelines use this" from a failed read — that is both the wrong answer
    // and the reassuring one, which is the worst combination before a delete.
    expect(screen.queryByTestId('preset-delete-usage')).not.toBeInTheDocument();
  });

  it('only asks for the count while the dialog is open', () => {
    setup();
    const [, enabled] = usageQuery.mock.calls[usageQuery.mock.calls.length - 1];
    expect(enabled).toBe(true);
  });
});

describe('the count never gates the delete', () => {
  it('confirms with usage present', async () => {
    const user = userEvent.setup();
    const onConfirm = setup({
      usage: { count: 12, atLeast: false, isLoading: false, isError: false },
    });

    const confirm = screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.DELETE_CONFIRM' });
    expect(confirm).not.toBeDisabled();
    await user.click(confirm);

    // A tombstone breaks nothing, so there is nothing to refuse. Blocking here would
    // deny a safe operation on the strength of a number.
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('still disables the confirm while a delete is in flight', () => {
    setup({ isPending: true });
    expect(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.DELETE_CONFIRM' })
    ).toBeDisabled();
  });
});
