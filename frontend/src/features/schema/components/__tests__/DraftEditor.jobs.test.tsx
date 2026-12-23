/**
 * The block screen's job pick: one `Job` select per saved field, beside its display pick. It
 * lists only the jobs the server would accept for this block and this field's type, saves the
 * whole list at once with the block's ETag, and moves a job another field holds.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options && !('defaultValue' in options) ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const FIELDS = [
  { fieldId: 'fld-a', displayName: 'Name', type: 'string' },
  { fieldId: 'fld-b', displayName: 'Label', type: 'string' },
  { fieldId: 'fld-c', displayName: 'Score', type: 'number' },
  { fieldId: 'fld-d', displayName: 'Parts', type: 'array' },
  { fieldId: 'fld-e', displayName: 'Created', type: 'datetime' },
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
    ref('fld-a', 'name'),
    ref('fld-b', 'label'),
    ref('fld-c', 'score'),
    ref('fld-d', 'parts'),
    ref('fld-e', 'created'),
  ],
  fieldSnapshot: [],
  granularityPolicy: null,
  contentHash: null,
  publishedAt: null,
} as unknown as BlockVersion;

/** A segment block, in the block read's own spelling. */
const block = (field_display: unknown[] = [], over: Record<string, unknown> = {}) =>
  ({
    blockId: 'blk-1',
    namespace: 'acme.interviews',
    plane: 'segment',
    scope: 'asset',
    origin: 'tenant',
    status: 'active',
    presentation: { field_display },
    ...over,
  }) as unknown as SchemaBlock;

const draw = (target: SchemaBlock, canChangeDisplay = true) =>
  render(
    <DraftEditor
      block={target}
      draft={VERSION}
      live={null}
      canEdit
      canPublish
      canChangeDisplay={canChangeDisplay}
    />
  );

const select = (field: string) => screen.getByTestId(`job-select-${field}`);

const optionNames = async (field: string) => {
  await userEvent.click(select(field));
  const options = (await screen.findAllByRole('option')).map((option) => option.textContent);
  await userEvent.keyboard('{Escape}');
  return options;
};

// The drag list is a lazy chunk: draw the editor once so React keeps the resolved module (see
// DraftEditor.display.test).
beforeAll(async () => {
  const view = draw(block());
  await screen.findAllByRole('button', { name: /DISPLAY\.GRIP_LABEL/ }, { timeout: 10_000 });
  view.unmount();
});

beforeEach(() => {
  updateBlock.mockReset();
  updateBlock.mockResolvedValue({});
  toast.error.mockReset();
});

describe('the job pick', () => {
  it('lists only the jobs legal for this block and this field’s type', async () => {
    draw(block());
    // A string field of a segment block.
    expect(await optionNames('name')).toEqual([
      'DISPLAY.JOBS.TITLE',
      'DISPLAY.JOBS.COLOR_KEY',
      'DISPLAY.JOBS.PROSE',
      'DISPLAY.JOBS.PROGRESS',
      'DISPLAY.JOBS.ROW_KIND',
    ]);
    // A number field, and an array field.
    expect(await optionNames('score')).toEqual([
      'DISPLAY.JOBS.CONFIDENCE',
      'DISPLAY.JOBS.COLOR_KEY',
      'DISPLAY.JOBS.PART_NUMBER',
    ]);
    expect(await optionNames('parts')).toEqual(['DISPLAY.JOBS.PART_RANGES']);
  });

  it('offers no pick for a field no job accepts', () => {
    draw(block());
    expect(screen.queryByTestId('job-pick-created')).toBeNull();
  });

  it('lists the record jobs on an entity block, and none on a plain asset block', async () => {
    const entity = draw(block([], { plane: 'asset', scope: 'entity' }));
    expect(await optionNames('name')).toEqual([
      'DISPLAY.JOBS.TITLE',
      'DISPLAY.JOBS.SUBTITLE',
      'DISPLAY.JOBS.THUMBNAIL',
    ]);
    expect(await optionNames('created')).toEqual(['DISPLAY.JOBS.SUBTITLE']);
    entity.unmount();
    draw(block([], { plane: 'asset', scope: 'asset' }));
    expect(screen.queryByTestId('job-pick-name')).toBeNull();
  });

  it('shows the saved job and its one-line description', () => {
    draw(block([{ name: 'name', show: 'card', job: 'title' }]));
    expect(within(select('name')).getByText('DISPLAY.JOBS.TITLE')).toBeInTheDocument();
    expect(screen.getByText('DISPLAY.JOB_DESCRIPTIONS.TITLE')).toBeInTheDocument();
    expect(select('name')).toHaveAttribute('aria-describedby', 'job-description-name');
  });

  it('saves one PATCH with the whole list when a job is picked', async () => {
    draw(block([{ name: 'label', show: 'more' }]));
    await userEvent.click(select('name'));
    await userEvent.click(await screen.findByRole('option', { name: 'DISPLAY.JOBS.TITLE' }));
    expect(updateBlock).toHaveBeenCalledTimes(1);
    expect(updateBlock.mock.calls[0][0]).toEqual({
      blockId: 'blk-1',
      presentation: {
        fieldDisplay: [
          { name: 'name', show: 'card', job: 'title' },
          { name: 'score', show: 'card' },
          { name: 'parts', show: 'card' },
          { name: 'created', show: 'card' },
          { name: 'label', show: 'more' },
        ],
      },
    });
  });

  it('moves a job another field holds: one PATCH, the other row cleared', async () => {
    draw(
      block([
        { name: 'name', show: 'card', job: 'title' },
        { name: 'label', show: 'card' },
      ])
    );
    await userEvent.click(select('label'));
    await userEvent.click(await screen.findByRole('option', { name: 'DISPLAY.JOBS.TITLE' }));
    expect(updateBlock).toHaveBeenCalledTimes(1);
    const sent = (updateBlock.mock.calls[0][0] as { presentation: { fieldDisplay: unknown[] } })
      .presentation.fieldDisplay;
    expect(sent).toContainEqual({ name: 'label', show: 'card', job: 'title' });
    expect(sent).toContainEqual({ name: 'name', show: 'card' });
    expect(sent.filter((entry) => (entry as { job?: string }).job === 'title')).toHaveLength(1);
  });

  it('clears a job with the select’s clear button', async () => {
    draw(block([{ name: 'name', show: 'card', job: 'title' }]));
    await userEvent.click(screen.getByRole('button', { name: /DISPLAY\.JOB_CLEAR/ }));
    const sent = (updateBlock.mock.calls[0][0] as { presentation: { fieldDisplay: unknown[] } })
      .presentation.fieldDisplay;
    expect(sent).toContainEqual({ name: 'name', show: 'card' });
  });

  it('keeps a job when the display pick of its field changes', async () => {
    draw(block([{ name: 'name', show: 'card', job: 'title' }]));
    await userEvent.click(
      within(
        screen.getByRole('radiogroup', { name: 'DISPLAY.PICK_FOR {"field":"name"}' })
      ).getByRole('radio', { name: 'DISPLAY.PICK_HIDDEN' })
    );
    const sent = (updateBlock.mock.calls[0][0] as { presentation: { fieldDisplay: unknown[] } })
      .presentation.fieldDisplay;
    expect(sent).toContainEqual({ name: 'name', show: 'hidden', job: 'title' });
  });

  it('says a hidden field is still drawn by its job', () => {
    draw(block([{ name: 'name', show: 'hidden', job: 'title' }]));
    expect(screen.getByTestId('job-hidden-note-name')).toHaveTextContent('DISPLAY.JOB_HIDDEN_NOTE');
  });

  it('shows the server’s text when a save is refused', async () => {
    updateBlock.mockRejectedValue(
      new ApiError({
        status: 422,
        error: { code: 'SCHEMA-083', message: 'title does not accept a number field.' } as never,
      })
    );
    draw(block());
    await userEvent.click(select('name'));
    await userEvent.click(await screen.findByRole('option', { name: 'DISPLAY.JOBS.TITLE' }));
    expect(await screen.findByText(/title does not accept a number field\./)).toBeInTheDocument();
    expect(toast.error).toHaveBeenCalled();
  });

  it('shows a reader the job as text, with no select', () => {
    draw(block([{ name: 'name', show: 'card', job: 'title' }]), false);
    expect(screen.queryByTestId('job-select-name')).toBeNull();
    expect(screen.getByTestId('job-readonly-name')).toHaveTextContent('DISPLAY.JOB_READONLY');
    expect(screen.queryByTestId('job-pick-label')).toBeNull();
  });
});
