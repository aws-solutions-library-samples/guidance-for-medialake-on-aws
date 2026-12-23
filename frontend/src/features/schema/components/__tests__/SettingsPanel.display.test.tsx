/**
 * The block's display settings: the unnamed-keys pick of an open block, and the plural name
 * and list columns of an entity or collection block. Each saves with the block's ETag through
 * the block update, in the camelCase request spelling. What each field is for (title,
 * confidence, …) is a job on the fields tab, not a pick here.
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

const { toast, updateBlock } = vi.hoisted(() => ({
  toast: { success: vi.fn(), error: vi.fn() },
  updateBlock: vi.fn(),
}));

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    preconditionFailure: actual.preconditionFailure,
    schemaErrorMessage: actual.schemaErrorMessage,
    useBlockConfig: () => ({
      isLoading: false,
      dataUpdatedAt: 1,
      data: {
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
      },
    }),
    useUpdateBlockConfig: () => ({ mutate: vi.fn(), isPending: false }),
    useCreateBlockDraft: () => ({ mutate: vi.fn(), isPending: false }),
    useReplaceBlockDraft: () => ({ mutate: vi.fn(), isPending: false }),
    useUpdateSchemaBlock: () => ({ mutate: updateBlock, isPending: false }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast,
}));

import { ApiError } from '@/shared/api';
import { SettingsPanel } from '../SettingsPanel';
import type { BlockVersion, SchemaBlock } from '../../types';

const block = (over: Partial<SchemaBlock> = {}): SchemaBlock =>
  ({
    blockId: 'blk-1',
    namespace: 'acme.editorial',
    plane: 'asset',
    scope: 'asset',
    origin: 'tenant',
    status: 'active',
    presentation: {},
    ...over,
  }) as SchemaBlock;

const version = (open: boolean) =>
  ({
    blockId: 'blk-1',
    version: '1.0.0',
    major: 1,
    minor: 0,
    patch: 0,
    status: 'active',
    open,
    fields: [
      { fieldId: 'f-label', name: 'label', required: false, tightenings: {} },
      { fieldId: 'f-score', name: 'score', required: false, tightenings: {} },
    ],
    fieldSnapshot: [],
  }) as unknown as BlockVersion;

function renderPanel(props: { block?: SchemaBlock; open?: boolean; canUpdate?: boolean } = {}) {
  return render(
    <SettingsPanel
      block={props.block ?? block()}
      live={version(props.open ?? false)}
      draft={null}
      canUpdate={props.canUpdate ?? true}
      canDraft
      canAdmin
    />
  );
}

beforeEach(() => {
  updateBlock.mockReset();
  toast.error.mockReset();
});

describe('the unnamed keys pick', () => {
  it('is shown for an open block and not for a closed one', () => {
    const { unmount } = renderPanel({ open: true });
    expect(screen.getByTestId('unnamed-keys-pick')).toBeInTheDocument();
    unmount();
    renderPanel({ open: false });
    expect(screen.queryByTestId('unnamed-keys-pick')).toBeNull();
  });

  it('reads the saved pick in either spelling', () => {
    const { unmount } = renderPanel({
      open: true,
      block: block({ presentation: { unnamed_keys: 'hidden' } as never }),
    });
    expect(screen.getByRole('radio', { name: 'SETTINGS.UNNAMED_KEYS_HIDDEN' })).toBeChecked();
    unmount();
    renderPanel({ open: true });
    // Missing reads as the default.
    expect(screen.getByRole('radio', { name: 'SETTINGS.UNNAMED_KEYS_MORE' })).toBeChecked();
  });

  it('saves the camelCase request key', async () => {
    renderPanel({ open: true });
    await userEvent.click(screen.getByRole('radio', { name: 'SETTINGS.UNNAMED_KEYS_HIDDEN' }));
    expect(updateBlock).toHaveBeenCalledTimes(1);
    expect(updateBlock.mock.calls[0][0]).toEqual({
      blockId: 'blk-1',
      presentation: { unnamedKeys: 'hidden' },
    });
  });

  it("shows the server's text when it refuses, and puts the pick back", async () => {
    updateBlock.mockImplementation((_input, options) =>
      options.onError(
        new ApiError({
          status: 422,
          error: { code: 'SCHEMA-099', message: 'The pick was refused.' } as never,
        })
      )
    );
    renderPanel({ open: true });
    await userEvent.click(screen.getByRole('radio', { name: 'SETTINGS.UNNAMED_KEYS_HIDDEN' }));

    expect(screen.getByTestId('display-settings-error')).toHaveTextContent(
      'The pick was refused. (SCHEMA-099)'
    );
    expect(toast.error).toHaveBeenCalled();
    expect(screen.getByRole('radio', { name: 'SETTINGS.UNNAMED_KEYS_MORE' })).toBeChecked();
  });

  it('is disabled for a reader', () => {
    renderPanel({ open: true, canUpdate: false });
    for (const radio of within(screen.getByTestId('unnamed-keys-pick')).getAllByRole('radio')) {
      expect(radio).toBeDisabled();
    }
  });
});

describe('the pointer picks are gone', () => {
  const segment = (presentation: Record<string, unknown> = {}) =>
    block({ plane: 'segment', presentation: presentation as never });

  it('draws no title, subtitle, thumbnail or confidence pick on any block', () => {
    for (const target of [
      segment({ field_display: [{ name: 'label', show: 'card', job: 'title' }] }),
      block({ scope: 'entity' }),
      block({ scope: 'collection' }),
    ]) {
      const { unmount } = renderPanel({ block: target });
      expect(screen.queryByTestId('row-field-picks')).toBeNull();
      for (const gone of ['TITLE_FIELD', 'SUBTITLE_FIELD', 'THUMBNAIL_FIELD', 'CONFIDENCE_FIELD']) {
        expect(screen.queryByText(`SETTINGS.${gone}`)).toBeNull();
      }
      unmount();
    }
  });

  it('draws no display section on a closed segment block: its jobs are picked per field', () => {
    renderPanel({ block: segment() });
    expect(screen.queryByText('SETTINGS.DISPLAY_TITLE')).toBeNull();
  });
});

describe('the display settings of an entity or collection block', () => {
  it('save the plural name and the list columns only, in the camelCase request spelling', async () => {
    renderPanel({
      block: block({
        scope: 'entity',
        presentation: { plural_display_name: 'People', list_columns: ['name', 'role'] } as never,
      }),
    });
    await userEvent.click(screen.getByRole('button', { name: 'SETTINGS.SAVE_DISPLAY' }));
    expect(updateBlock.mock.calls[0][0]).toEqual({
      blockId: 'blk-1',
      presentation: { pluralDisplayName: 'People', listColumns: ['name', 'role'] },
    });
  });

  it("show the server's text when a save is refused", async () => {
    updateBlock.mockImplementation((_input, options) =>
      options.onError(
        new ApiError({
          status: 422,
          error: { code: 'SCHEMA-026', message: 'listColumns is not a field.' } as never,
        })
      )
    );
    renderPanel({ block: block({ scope: 'entity' }) });
    await userEvent.click(screen.getByRole('button', { name: 'SETTINGS.SAVE_DISPLAY' }));
    expect(screen.getByTestId('display-settings-error')).toHaveTextContent(
      'listColumns is not a field. (SCHEMA-026)'
    );
  });
});
