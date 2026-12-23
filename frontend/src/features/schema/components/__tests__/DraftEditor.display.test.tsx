/**
 * The block screen's display settings: three groups in the order a card draws them, a
 * three-way pick per saved field, and the whole list saved at once with the block's ETag.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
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

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast };
});

import { ApiError } from '@/shared/api';
import { DraftEditor } from '../DraftEditor';
import type { BlockVersion, SchemaBlock } from '../../types';

const ref = (fieldId: string, name: string, required = false) => ({
  fieldId,
  name,
  required,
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
  fields: [ref('fld-a', 'headline'), ref('fld-b', 'subtitle'), ref('fld-c', 'summary')],
  fieldSnapshot: [],
  granularityPolicy: null,
  contentHash: null,
  publishedAt: null,
} as unknown as BlockVersion;

// The block read's own spelling.
const block = (presentation: Record<string, unknown> = {}) =>
  ({
    blockId: 'blk-1',
    namespace: 'acme.editorial',
    plane: 'asset',
    scope: 'asset',
    origin: 'tenant',
    status: 'active',
    presentation,
  }) as unknown as SchemaBlock;

const names = (group: string) =>
  within(screen.getByTestId(`display-group-${group}`))
    .getAllByRole('textbox', { name: /MAJORS\.REFERENCE_NAME_FOR/ })
    .map((input) => (input as HTMLInputElement).value);

const pickFor = (field: string) =>
  screen.getByRole('radiogroup', { name: `DISPLAY.PICK_FOR {"field":"${field}"}` });

const choose = (field: string, state: 'CARD' | 'MORE' | 'HIDDEN') =>
  userEvent.click(within(pickFor(field)).getByRole('radio', { name: `DISPLAY.PICK_${state}` }));

const entry = (name: string, show: 'card' | 'more' | 'hidden') => ({ name, show });

// The drag list is a lazy chunk, and the editor draws plain rows until React has resolved it.
// On a busy runner that first reveal took longer than the one second a lookup waits, even with
// the module already imported. So the editor is drawn once here and a grip is awaited with a
// long wait: React keeps the resolved chunk, and every test then draws its grips at once.
beforeAll(async () => {
  const view = render(
    <DraftEditor
      block={block({})}
      draft={VERSION}
      live={null}
      canEdit
      canPublish
      canChangeDisplay
    />
  );
  await screen.findAllByRole('button', { name: /DISPLAY\.GRIP_LABEL/ }, { timeout: 10_000 });
  view.unmount();
});

beforeEach(() => {
  updateBlock.mockReset();
  updateBlock.mockResolvedValue({});
  toast.error.mockReset();
  draftMutation.mutate.mockReset();
  draftMutation.mutateAsync.mockReset();
});

describe('DraftEditor display settings', () => {
  it('draws the three groups in the order a card draws them, with a count line and a note', () => {
    render(
      <DraftEditor
        block={block({
          field_display: [
            entry('summary', 'card'),
            entry('subtitle', 'more'),
            entry('headline', 'card'),
          ],
        })}
        draft={{ ...VERSION, fields: [...VERSION.fields, ref('fld-d', 'mood')] } as BlockVersion}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    // `mood` is in no list: a field with no choice is shown, after the listed ones.
    expect(names('shown')).toEqual(['summary', 'headline', 'mood']);
    expect(names('more')).toEqual(['subtitle']);
    expect(screen.queryByTestId('display-group-hidden')).toBeNull();
    expect(screen.getByTestId('display-count')).toHaveTextContent('"shown":3,"more":1,"hidden":0');
    expect(screen.getByTestId('display-note')).toHaveTextContent('DISPLAY.NOT_SECURITY');
    expect(
      within(pickFor('subtitle')).getByRole('radio', { name: 'DISPLAY.PICK_MORE' })
    ).toBeChecked();
    expect(
      within(pickFor('headline')).getByRole('radio', { name: 'DISPLAY.PICK_CARD' })
    ).toBeChecked();
  });

  it('draws a Hidden group, with no pick checked wrongly and no grip', async () => {
    render(
      <DraftEditor
        block={block({ field_display: [entry('subtitle', 'hidden')] })}
        draft={VERSION}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    expect(names('hidden')).toEqual(['subtitle']);
    expect(names('shown')).toEqual(['headline', 'summary']);
    expect(
      within(pickFor('subtitle')).getByRole('radio', { name: 'DISPLAY.PICK_HIDDEN' })
    ).toBeChecked();
    // The shown rows get grips once the lazy list loads; the hidden row never does.
    await screen.findByRole('button', { name: 'DISPLAY.GRIP_LABEL {"field":"headline"}' });
    expect(
      within(screen.getByTestId('display-group-hidden')).queryByRole('button', {
        name: /DISPLAY\.GRIP_LABEL/,
      })
    ).toBeNull();
  });

  it('a change moves the row to the end of its new group and sends the whole list, in one PATCH', async () => {
    render(
      <DraftEditor
        block={block({ field_display: [entry('subtitle', 'more')] })}
        draft={VERSION}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    await choose('headline', 'MORE');

    expect(updateBlock).toHaveBeenCalledTimes(1);
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        // Shown rows, then under-more rows (the row at the end), then hidden rows.
        fieldDisplay: [
          entry('summary', 'card'),
          entry('subtitle', 'more'),
          entry('headline', 'more'),
        ],
      },
    });
    // The draft is separate: no save, and the save button stays off.
    expect(draftMutation.mutateAsync).not.toHaveBeenCalled();
    expect(screen.getByText('DRAFT.SAVE').closest('button')).toBeDisabled();
    // The row moved at once to the other group.
    await waitFor(() => expect(names('more')).toEqual(['subtitle', 'headline']));
    // The pick keeps the keyboard where it was.
    await waitFor(() =>
      expect(
        within(pickFor('headline')).getByRole('radio', { name: 'DISPLAY.PICK_MORE' })
      ).toHaveFocus()
    );
  });

  it('hiding a row puts it last in the list, and showing it again puts it last among the shown', async () => {
    render(
      <DraftEditor
        block={block({ field_display: [entry('headline', 'hidden')] })}
        draft={VERSION}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    await choose('headline', 'CARD');
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        fieldDisplay: [
          entry('subtitle', 'card'),
          entry('summary', 'card'),
          entry('headline', 'card'),
        ],
      },
    });
    updateBlock.mockClear();
    await choose('subtitle', 'HIDDEN');
    expect(updateBlock).toHaveBeenCalledWith({
      blockId: 'blk-1',
      presentation: {
        fieldDisplay: [
          entry('summary', 'card'),
          entry('headline', 'card'),
          entry('subtitle', 'hidden'),
        ],
      },
    });
  });

  it('works on a block with no draft, from the live version', async () => {
    render(
      <DraftEditor
        block={block()}
        draft={null}
        live={{ ...VERSION, status: 'active', version: '1.2.0' } as BlockVersion}
        canEdit={false}
        canPublish={false}
        canChangeDisplay
      />
    );
    await choose('summary', 'HIDDEN');
    expect(updateBlock).toHaveBeenCalledTimes(1);
  });

  it('warns when a required field is hidden, and only then', () => {
    const required = {
      ...VERSION,
      fields: [
        ref('fld-a', 'headline', true),
        ref('fld-b', 'subtitle', true),
        ref('fld-c', 'summary'),
      ],
    } as BlockVersion;
    render(
      <DraftEditor
        block={block({ field_display: [entry('subtitle', 'hidden'), entry('summary', 'hidden')] })}
        draft={required}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    expect(screen.getByTestId('display-required-hidden-subtitle')).toHaveTextContent(
      'DISPLAY.REQUIRED_HIDDEN'
    );
    expect(screen.queryByTestId('display-required-hidden-headline')).toBeNull();
    expect(screen.queryByTestId('display-required-hidden-summary')).toBeNull();
  });

  it('a 412 says the block changed and was reloaded, and the row stays where it was', async () => {
    updateBlock.mockRejectedValue(
      new ApiError({
        status: 412,
        error: { code: 'SCHEMA-060', message: 'stale' } as never,
      })
    );
    render(
      <DraftEditor
        block={block()}
        draft={VERSION}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    await choose('headline', 'HIDDEN');

    expect(await screen.findByTestId('display-error')).toHaveTextContent('DISPLAY.STALE');
    expect(names('shown')).toEqual(['headline', 'subtitle', 'summary']);
    expect(screen.queryByTestId('display-group-hidden')).toBeNull();
    expect(
      within(pickFor('headline')).getByRole('radio', { name: 'DISPLAY.PICK_CARD' })
    ).toBeChecked();
  });

  it("shows the server's own text, and moves the row back, when the save fails", async () => {
    updateBlock.mockRejectedValue(
      new ApiError({
        status: 422,
        error: { code: 'SCHEMA-081', message: 'nope is not a field of this block.' } as never,
      })
    );
    render(
      <DraftEditor
        block={block()}
        draft={VERSION}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    await choose('summary', 'MORE');

    expect(await screen.findByTestId('display-error')).toHaveTextContent(
      'nope is not a field of this block. (SCHEMA-081)'
    );
    expect(toast.error).toHaveBeenCalled();
    await waitFor(() => expect(names('shown')).toEqual(['headline', 'subtitle', 'summary']));
  });

  it('a reader sees every pick disabled, with the reason', () => {
    render(
      <DraftEditor
        block={block()}
        draft={VERSION}
        live={null}
        canEdit={false}
        canPublish={false}
        canChangeDisplay={false}
        displayLockedReason="Platform administrators only."
      />
    );
    for (const radio of within(pickFor('headline')).getAllByRole('radio')) {
      expect(radio).toBeDisabled();
    }
    expect(screen.getByTestId('display-locked')).toHaveTextContent('Platform administrators only.');
  });

  it('disables the picks of a platform block for a tenant, with the reason', () => {
    render(
      <DraftEditor
        block={{ ...block(), origin: 'system' } as SchemaBlock}
        draft={VERSION}
        live={null}
        canEdit={false}
        canPublish={false}
        canChangeDisplay={false}
        showGrip
        displayLockedReason="A platform block's card settings can be changed by a platform administrator only."
      />
    );
    for (const radio of within(pickFor('summary')).getAllByRole('radio')) {
      expect(radio).toBeDisabled();
    }
    expect(screen.getByTestId('display-locked')).toHaveTextContent('platform administrator only');
  });

  it('gives a field added to the draft and not yet saved no pick, and does not mark it dirty by a pick', async () => {
    render(
      <DraftEditor
        block={block()}
        draft={{ ...VERSION, fields: [ref('fld-a', 'headline')] } as BlockVersion}
        live={null}
        canEdit
        canPublish
        canChangeDisplay
      />
    );
    expect(screen.getAllByRole('radiogroup', { name: /DISPLAY\.PICK_FOR/ })).toHaveLength(1);

    // Add `Mood` from the catalog: it exists only in the editor's own state until saved.
    await userEvent.click(screen.getByRole('button', { name: /MAJORS\.ADD_FIELD/ }));
    await userEvent.click(await screen.findByRole('option', { name: /Mood/ }));
    expect(
      await screen.findByRole('textbox', {
        name: /MAJORS\.REFERENCE_NAME_FOR {"field":"Mood"}/,
      })
    ).toBeInTheDocument();
    // Still one pick: the new row has none until the draft is saved.
    expect(screen.getAllByRole('radiogroup', { name: /DISPLAY\.PICK_FOR/ })).toHaveLength(1);

    // A pick on the saved row leaves the draft's own state alone: the save button stays as the
    // unsaved addition made it, and the pick did not call the draft save.
    await choose('headline', 'HIDDEN');
    expect(draftMutation.mutateAsync).not.toHaveBeenCalled();
  });
});
