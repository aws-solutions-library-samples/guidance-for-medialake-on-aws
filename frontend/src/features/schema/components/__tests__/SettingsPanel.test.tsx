/**
 * Settings: the loose-blob switch needs an open block, index flags only turn on, write mode
 * and versioning are admin-only, and a 412 re-reads and says so.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const { toast, updateConfig } = vi.hoisted(() => ({
  toast: { success: vi.fn(), error: vi.fn() },
  updateConfig: vi.fn(),
}));
let config: Record<string, unknown>;

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    preconditionFailure: actual.preconditionFailure,
    schemaErrorMessage: actual.schemaErrorMessage,
    useBlockConfig: () => ({ isLoading: false, data: config, dataUpdatedAt: 1 }),
    useUpdateBlockConfig: () => ({ mutate: updateConfig, isPending: false }),
    useCreateBlockDraft: () => ({ mutate: vi.fn(), isPending: false }),
    useReplaceBlockDraft: () => ({ mutate: vi.fn(), isPending: false }),
    useUpdateSchemaBlock: () => ({ mutate: vi.fn(), isPending: false }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast,
}));

import { ApiError } from '@/shared/api';
import { SettingsPanel } from '../SettingsPanel';
import type { BlockVersion, SchemaBlock } from '../../types';

const BLOCK = {
  blockId: 'blk-1',
  namespace: 'acme.editorial',
  plane: 'asset',
  scope: 'asset',
  origin: 'tenant',
  status: 'active',
  presentation: {},
} as SchemaBlock;

const floor = (searchable: boolean) => ({
  editable: true,
  searchable,
  filterable: false,
  sortable: false,
  matchStrategies: [],
});

const LIVE = {
  blockId: 'blk-1',
  version: '1.0.0',
  major: 1,
  minor: 0,
  patch: 0,
  status: 'active',
  open: true,
  fields: [
    { fieldId: 'f-title', name: 'title', required: false, tightenings: {} },
    { fieldId: 'f-box', name: 'box', required: false, tightenings: {} },
  ],
  fieldSnapshot: [
    { fieldId: 'f-title', type: 'string', capabilityFloor: floor(true), constraints: {} },
    { fieldId: 'f-box', type: 'boundingBox', capabilityFloor: floor(false), constraints: {} },
  ],
} as unknown as BlockVersion;

beforeEach(() => {
  updateConfig.mockReset();
  toast.error.mockReset();
  config = {
    versioningEnabled: true,
    promotionPolicy: {
      writeMode: 'direct',
      confidenceThreshold: 0,
      requireCompliant: false,
      requireDistinctPromoter: false,
    },
    aliasPolicy: null,
    appliesTo: [],
    indexing: {},
    looseBlobIndex: false,
  };
});

function renderPanel(overrides: Partial<Parameters<typeof SettingsPanel>[0]> = {}) {
  return render(
    <SettingsPanel
      block={BLOCK}
      live={LIVE}
      draft={null}
      canUpdate
      canDraft
      canAdmin
      {...overrides}
    />
  );
}

describe('SettingsPanel', () => {
  it('turns on the loose-blob switch of an open block', async () => {
    renderPanel();
    await userEvent.click(screen.getByRole('switch', { name: 'SETTINGS.LOOSE_SWITCH' }));
    expect(updateConfig.mock.calls[0][0]).toEqual({ looseBlobIndex: true });
  });

  it('refuses the loose-blob switch on a closed block, with the reason', () => {
    renderPanel({ live: { ...LIVE, open: false } });
    expect(screen.getByRole('switch', { name: 'SETTINGS.LOOSE_SWITCH' })).toBeDisabled();
    expect(screen.getByText('SETTINGS.LOOSE_NEEDS_OPEN')).toBeInTheDocument();
  });

  it('keeps an on flag on and a flag the type cannot carry off', async () => {
    renderPanel();
    const onFlag = screen.getByRole('checkbox', {
      name: 'SETTINGS.FLAG_FOR {"flag":"SETTINGS.FLAG_SEARCHABLE","field":"title"}',
    });
    expect(onFlag).toBeChecked();
    expect(onFlag).toBeDisabled();
    expect(
      screen.getByRole('checkbox', {
        name: 'SETTINGS.FLAG_FOR {"flag":"SETTINGS.FLAG_FILTERABLE","field":"box"}',
      })
    ).toBeDisabled();
    await userEvent.click(
      screen.getByRole('checkbox', {
        name: 'SETTINGS.FLAG_FOR {"flag":"SETTINGS.FLAG_FILTERABLE","field":"title"}',
      })
    );
    await userEvent.click(screen.getByText('SETTINGS.SAVE_FLAGS {"count":1}'));
    expect(updateConfig.mock.calls[0][0]).toEqual({ indexing: { title: { filterable: true } } });
  });

  it('says the settings were reloaded after a 412', async () => {
    updateConfig.mockImplementation((_input, { onError }) =>
      onError(
        new ApiError({ status: 412, error: { code: 'SCHEMA-060', message: 'stale' } } as never)
      )
    );
    renderPanel();
    await userEvent.click(screen.getByRole('switch', { name: 'SETTINGS.LOOSE_SWITCH' }));
    expect(toast.error).toHaveBeenCalledWith('SETTINGS.STALE');
  });

  it('an admin turns versioning off on a direct block', async () => {
    renderPanel();
    await userEvent.click(screen.getByRole('switch', { name: 'SETTINGS.VERSIONING' }));
    expect(screen.queryByText('SETTINGS.REVIEW_NEEDS_VERSIONING')).not.toBeInTheDocument();
    await userEvent.click(screen.getByText('SETTINGS.SAVE_GOVERNANCE'));
    expect(updateConfig.mock.calls[0][0]).toEqual({ versioningEnabled: false });
  });

  it('shows the review-needs-versioning rule and holds the save', async () => {
    config = {
      ...config,
      promotionPolicy: { ...(config.promotionPolicy as object), writeMode: 'review' },
    };
    renderPanel();
    await userEvent.click(screen.getByRole('switch', { name: 'SETTINGS.VERSIONING' }));
    expect(screen.getByText('SETTINGS.REVIEW_NEEDS_VERSIONING')).toBeInTheDocument();
    expect(screen.getByText('SETTINGS.SAVE_GOVERNANCE').closest('button')).toBeDisabled();
  });

  it('an editor cannot change write mode or versioning; a reader changes nothing', () => {
    const { unmount } = renderPanel({ canAdmin: false });
    expect(screen.getByRole('switch', { name: 'SETTINGS.VERSIONING' })).toBeDisabled();
    expect(screen.getByText('SETTINGS.ADMIN_ONLY')).toBeInTheDocument();
    unmount();
    renderPanel({ canAdmin: false, canUpdate: false, canDraft: false });
    expect(screen.queryByText('SETTINGS.SAVE_GOVERNANCE')).not.toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'SETTINGS.LOOSE_SWITCH' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: 'SETTINGS.OPEN_SWITCH_NEW_DRAFT' })).toBeDisabled();
  });

  it('keeps an entity block on its side of defining a type or extending one', async () => {
    config = { ...config, appliesTo: ['person'] };
    renderPanel({ block: { ...BLOCK, scope: 'entity' } });
    const input = screen.getByRole('textbox', { name: 'BLOCKS.FIELD_APPLIES_TO_ENTITY_TYPES' });
    await userEvent.clear(input);
    expect(screen.getByText('SETTINGS.APPLIES_CROSSES_KIND')).toBeInTheDocument();
    expect(screen.getByText('SETTINGS.SAVE_APPLIES').closest('button')).toBeDisabled();
  });
});
