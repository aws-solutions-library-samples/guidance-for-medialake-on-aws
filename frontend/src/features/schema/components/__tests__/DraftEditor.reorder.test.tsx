/**
 * Drag to reorder on the block screen: by pointer and by keyboard, each saving the whole
 * display order in one PATCH, with the rows moving back when the save fails.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options && !('defaultValue' in options) ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const FIELDS = [
  { fieldId: 'fld-a', displayName: 'Headline', type: 'string' },
  { fieldId: 'fld-b', displayName: 'Subtitle', type: 'string' },
  { fieldId: 'fld-c', displayName: 'Summary', type: 'string' },
  { fieldId: 'fld-d', displayName: 'Mood', type: 'string' },
];

const updateBlock = vi.fn();
const draftMutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    schemaErrorMessage: actual.schemaErrorMessage,
    schemaErrorStatus: actual.schemaErrorStatus,
    useSchemaFieldsInfinite: () => ({
      data: { pages: [{ data: { items: FIELDS } }] },
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: vi.fn(),
    }),
    useCreateBlockDraft: () => draftMutation,
    useReplaceBlockDraft: () => draftMutation,
    useDropBlockDraft: () => draftMutation,
    usePreviewBlockDraft: () => draftMutation,
    usePublishBlockDraft: () => draftMutation,
    useUpdateSchemaBlock: () => ({
      mutateAsync: (input: unknown) => updateBlock(input),
      isPending: false,
    }),
    useBlockImpact: () => ({ isLoading: false, data: { liveVersions: [] } }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { success: vi.fn(), error: vi.fn() } };
});

import { ApiError } from '@/shared/api';
import { DraftEditor } from '../DraftEditor';
import type { BlockVersion, SchemaBlock } from '../../types';

const ref = (fieldId: string, name: string) => ({
  fieldId,
  name,
  required: false,
  tightenings: {},
});

const VERSION = {
  blockId: 'blk-1',
  version: null,
  major: 1,
  minor: 0,
  patch: 0,
  baseVersion: '1.2.0',
  status: 'draft',
  open: false,
  fields: [
    ref('fld-a', 'headline'),
    ref('fld-b', 'subtitle'),
    ref('fld-c', 'summary'),
    ref('fld-d', 'mood'),
  ],
  fieldSnapshot: [],
  granularityPolicy: null,
  contentHash: null,
  publishedAt: null,
} as unknown as BlockVersion;

const BLOCK = {
  blockId: 'blk-1',
  namespace: 'acme.editorial',
  plane: 'asset',
  scope: 'asset',
  origin: 'tenant',
  status: 'active',
  presentation: { field_display: [{ name: 'mood', show: 'more' }] },
} as unknown as SchemaBlock;

const entry = (name: string, show: 'card' | 'more' | 'hidden') => ({ name, show });

const names = (group: string) =>
  within(screen.getByTestId(`display-group-${group}`))
    .getAllByRole('textbox', { name: /MAJORS\.REFERENCE_NAME_FOR/ })
    .map((input) => (input as HTMLInputElement).value);

const grip = (field: string) =>
  screen.getByRole('button', { name: `DISPLAY.GRIP_LABEL {"field":"${field}"}` });

const ROW_HEIGHT = 60;
let restoreRect: (() => void) | null = null;

/** jsdom has no layout: give every sortable row a box, stacked in its list's order. */
function layOutRows() {
  const original = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = function rect(this: Element) {
    const row = this.closest('li[data-field]');
    const index =
      row && row.parentElement ? Array.from(row.parentElement.children).indexOf(row) : 0;
    const top = this instanceof HTMLLIElement ? index * ROW_HEIGHT : index * ROW_HEIGHT + 4;
    const height = this instanceof HTMLLIElement ? ROW_HEIGHT : 24;
    return {
      top,
      bottom: top + height,
      left: 0,
      right: 300,
      width: 300,
      height,
      x: 0,
      y: top,
      toJSON: () => ({}),
    } as DOMRect;
  };
  restoreRect = () => {
    Element.prototype.getBoundingClientRect = original;
  };
}

function renderEditor(props: Partial<React.ComponentProps<typeof DraftEditor>> = {}) {
  return render(
    <DraftEditor
      block={BLOCK}
      draft={VERSION}
      live={null}
      canEdit
      canPublish
      canChangeDisplay
      {...props}
    />
  );
}

beforeEach(() => {
  updateBlock.mockReset();
  updateBlock.mockResolvedValue({});
  layOutRows();
});

afterEach(() => {
  restoreRect?.();
});

// The drag list is a lazy chunk, and the editor draws plain rows until React has resolved it.
// On a busy runner that first reveal took longer than the one second a lookup waits, even with
// the module already imported. So the editor is drawn once here and a grip is awaited with a
// long wait: React keeps the resolved chunk, and every test then draws its grips at once.
beforeAll(async () => {
  const view = renderEditor();
  await screen.findAllByRole('button', { name: /DISPLAY\.GRIP_LABEL/ }, { timeout: 10_000 });
  view.unmount();
});

describe('drag to reorder', () => {
  it('moves a row with the keyboard and sends the whole order in one PATCH', async () => {
    renderEditor();
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"headline"}',
    });
    expect(names('shown')).toEqual(['headline', 'subtitle', 'summary']);

    handle.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard(' ');

    await waitFor(() => expect(updateBlock).toHaveBeenCalledTimes(1));
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        // The whole list: the shown rows, then the rows under more, then the hidden rows.
        fieldDisplay: [
          entry('subtitle', 'card'),
          entry('headline', 'card'),
          entry('summary', 'card'),
          entry('mood', 'more'),
        ],
      },
    });
    await waitFor(() => expect(names('shown')).toEqual(['subtitle', 'headline', 'summary']));
    // Focus stays on the row that moved.
    await waitFor(() => expect(grip('headline')).toHaveFocus());
  });

  it('Escape cancels a lifted row and sends nothing', async () => {
    renderEditor();
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"headline"}',
    });
    handle.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard('{Escape}');

    expect(updateBlock).not.toHaveBeenCalled();
    expect(names('shown')).toEqual(['headline', 'subtitle', 'summary']);
  });

  it('moves a row by pointer and sends the whole order in one PATCH', async () => {
    renderEditor();
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"summary"}',
    });
    // Third row to the top: press on its grip, move up past two rows, release.
    const start = { clientX: 10, clientY: 2 * ROW_HEIGHT + 16 };
    fireEvent.pointerDown(handle, { ...start, button: 0, isPrimary: true, pointerId: 1 });
    await act(async () => {
      fireEvent.pointerMove(document, { clientX: 10, clientY: 2 * ROW_HEIGHT, pointerId: 1 });
    });
    await act(async () => {
      fireEvent.pointerMove(document, { clientX: 10, clientY: 4, pointerId: 1 });
    });
    await act(async () => {
      fireEvent.pointerUp(document, { clientX: 10, clientY: 4, pointerId: 1 });
    });

    await waitFor(() => expect(updateBlock).toHaveBeenCalledTimes(1));
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        fieldDisplay: [
          entry('summary', 'card'),
          entry('headline', 'card'),
          entry('subtitle', 'card'),
          entry('mood', 'more'),
        ],
      },
    });
  });

  it('moves the row back, with the server text, when the save fails', async () => {
    updateBlock.mockRejectedValue(
      new ApiError({
        status: 422,
        error: { code: 'SCHEMA-081', message: 'summary is not a field.' } as never,
      })
    );
    renderEditor();
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"headline"}',
    });
    handle.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard(' ');

    expect(await screen.findByTestId('display-error')).toHaveTextContent(
      'summary is not a field. (SCHEMA-081)'
    );
    await waitFor(() => expect(names('shown')).toEqual(['headline', 'subtitle', 'summary']));
  });

  it('keeps a row inside its group: the under-more group reorders on its own', async () => {
    renderEditor({
      block: {
        ...BLOCK,
        presentation: { field_display: [entry('subtitle', 'more'), entry('mood', 'more')] },
      } as SchemaBlock,
    });
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"subtitle"}',
    });
    handle.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard(' ');

    await waitFor(() => expect(updateBlock).toHaveBeenCalledTimes(1));
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        fieldDisplay: [
          entry('headline', 'card'),
          entry('summary', 'card'),
          entry('mood', 'more'),
          entry('subtitle', 'more'),
        ],
      },
    });
  });

  it('draws no grip for a reader', () => {
    renderEditor({ canChangeDisplay: false, showGrip: false, canEdit: false, canPublish: false });
    expect(screen.queryByRole('button', { name: /DISPLAY\.GRIP_LABEL/ })).toBeNull();
  });

  it('draws a disabled grip, with the reason, for a tenant on a platform block', async () => {
    renderEditor({
      canChangeDisplay: false,
      showGrip: true,
      displayLockedReason: 'Platform administrators only.',
    });
    const handle = await screen.findByRole('button', {
      name: 'DISPLAY.GRIP_LABEL {"field":"headline"}',
    });
    expect(handle).toHaveAttribute('aria-disabled', 'true');
    expect(handle).toHaveAttribute('title', 'Platform administrators only.');
    handle.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard(' ');
    expect(updateBlock).not.toHaveBeenCalled();
  });

  it('gives a field added to the draft and not yet saved no grip', async () => {
    renderEditor({
      draft: { ...VERSION, fields: [ref('fld-a', 'headline')] } as BlockVersion,
    });
    await screen.findByRole('button', { name: 'DISPLAY.GRIP_LABEL {"field":"headline"}' });
    expect(screen.getAllByRole('button', { name: /DISPLAY\.GRIP_LABEL/ })).toHaveLength(1);
  });
});
