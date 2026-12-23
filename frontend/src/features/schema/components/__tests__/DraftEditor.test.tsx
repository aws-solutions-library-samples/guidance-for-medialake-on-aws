/**
 * The draft editor: one edit-then-publish flow on the block's single draft.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options && !('defaultValue' in options) ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const FIELDS = [
  { fieldId: 'fld-enum', displayName: 'Story Type', type: 'enum' },
  { fieldId: 'fld-text', displayName: 'Headline', type: 'string' },
];

/** What the field list hook answers. A test swaps it to model a catalog of several pages. */
const fetchNextPage = vi.fn();
const fieldsQuery = {
  current: (): unknown => ({
    data: { pages: [{ data: { items: FIELDS } }] },
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage,
  }),
};

const mutations = {
  create: vi.fn(),
  save: vi.fn(),
  drop: vi.fn(),
  preview: vi.fn(),
  publish: vi.fn(),
};
const mutation = (fn: (typeof mutations)[keyof typeof mutations]) => ({
  mutate: fn,
  mutateAsync: (input: unknown) =>
    new Promise((resolve, reject) => fn(input, { onSuccess: resolve, onError: reject } as never)),
  isPending: false,
});

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    schemaErrorMessage: actual.schemaErrorMessage,
    schemaErrorStatus: actual.schemaErrorStatus,
    useUpdateSchemaBlock: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useSchemaFieldsInfinite: () => fieldsQuery.current(),
    useCreateBlockDraft: () => mutation(mutations.create),
    useReplaceBlockDraft: () => mutation(mutations.save),
    useDropBlockDraft: () => mutation(mutations.drop),
    usePreviewBlockDraft: () => mutation(mutations.preview),
    usePublishBlockDraft: () => mutation(mutations.publish),
    useBlockImpact: () => ({
      isLoading: false,
      data: {
        liveVersions: [{ major: 1, version: '1.2.0', status: 'active' }],
        extensions: [],
        variantLanes: [],
      },
    }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return {
    ...actual,
    toast: { success: vi.fn(), error: vi.fn() },
    Select: ({
      label,
      items,
      onSelectionChange,
    }: {
      label: string;
      items: Array<{ id: string; label: string }>;
      onSelectionChange: (key: string) => void;
    }) => (
      <select aria-label={label} onChange={(e) => onSelectionChange(e.target.value)}>
        <option value="">-</option>
        {items.map((item) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </select>
    ),
  };
});

import { ApiError } from '@/shared/api';
import { DraftEditor } from '../DraftEditor';
import type { BlockVersion, SchemaBlock } from '../../types';

const BLOCK = {
  blockId: 'blk-1',
  namespace: 'acme.editorial',
  plane: 'asset',
  scope: 'asset',
  origin: 'tenant',
  status: 'active',
} as SchemaBlock;

const DRAFT = {
  blockId: 'blk-1',
  version: null,
  major: 1,
  minor: 0,
  patch: 0,
  baseVersion: '1.2.0',
  status: 'draft',
  open: false,
  fields: [{ fieldId: 'fld-text', name: 'headline', required: false, tightenings: {} }],
  fieldSnapshot: [],
  granularityPolicy: null,
  contentHash: null,
  publishedAt: null,
} as BlockVersion;

beforeEach(() => {
  Object.values(mutations).forEach((fn) => fn.mockReset());
  fetchNextPage.mockReset();
  fieldsQuery.current = () => ({
    data: { pages: [{ data: { items: FIELDS } }] },
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage,
  });
});

describe('DraftEditor', () => {
  it('saves the edited draft, then shows the server preview and publishes', async () => {
    mutations.save.mockImplementation((_input, { onSuccess }) => onSuccess(DRAFT));
    mutations.preview.mockImplementation((_input, { onSuccess }) =>
      onSuccess({
        bump: 'minor',
        version: '1.3.0',
        baseVersion: '1.2.0',
        changes: [
          { bump: 'minor', kind: 'optional_field_added', subject: 'storyType', detail: '' },
        ],
      })
    );
    mutations.publish.mockImplementation((_input, { onSuccess }) =>
      onSuccess({ version: { version: '1.3.0' } })
    );
    render(<DraftEditor block={BLOCK} draft={DRAFT} live={null} canEdit canPublish />);

    await userEvent.selectOptions(screen.getByLabelText('MAJORS.ADD_FIELD'), 'fld-enum');
    await userEvent.type(screen.getByRole('textbox', { name: 'MAJORS.ALLOWED_VALUES' }), 'a, b');
    await userEvent.click(screen.getByText('MAJORS.PUBLISH'));

    // The edit is saved before the preview, with the enum vocabulary as a tightening.
    const [content] = mutations.save.mock.calls[0];
    expect(content.fields).toEqual([
      { fieldId: 'fld-text', name: 'headline', required: false },
      {
        fieldId: 'fld-enum',
        name: 'storyType',
        required: false,
        tightenings: { enum: ['a', 'b'] },
      },
    ]);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('MAJORS.BUMP_KIND_MINOR')).toBeInTheDocument();
    expect(within(dialog).getByText('MAJORS.CHANGE.OPTIONAL_FIELD_ADDED')).toBeInTheDocument();
    expect(
      within(dialog).getByText('MAJORS.IMPACT_LIVE {"version":"1.2.0","status":"active"}')
    ).toBeInTheDocument();
    await userEvent.click(within(dialog).getByText('MAJORS.PUBLISH'));
    expect(mutations.publish).toHaveBeenCalled();
  });

  it("shows the server's refusal of a draft that changes nothing", async () => {
    mutations.preview.mockImplementation((_input, { onError }) =>
      onError(
        new ApiError({
          status: 422,
          error: { code: 'SCHEMA-072', message: 'The draft is the same as its base version.' },
        } as never)
      )
    );
    render(<DraftEditor block={BLOCK} draft={DRAFT} live={null} canEdit canPublish />);
    await userEvent.click(screen.getByText('MAJORS.PUBLISH'));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        'The draft is the same as its base version. (SCHEMA-072)'
      )
    );
  });

  it('starts a draft from the live version', async () => {
    render(<DraftEditor block={BLOCK} draft={null} live={DRAFT} canEdit canPublish />);
    await userEvent.click(screen.getByText('DRAFT.START'));
    expect(mutations.create).toHaveBeenCalled();
  });

  it('a reader sees the live fields and no authoring controls', () => {
    render(
      <DraftEditor block={BLOCK} draft={DRAFT} live={null} canEdit={false} canPublish={false} />
    );
    expect(screen.queryByText('DRAFT.SAVE')).not.toBeInTheDocument();
    expect(screen.queryByText('MAJORS.PUBLISH')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('MAJORS.ADD_FIELD')).not.toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: 'MAJORS.REFERENCE_NAME_FOR {"field":"Headline"}' })
    ).toBeDisabled();
  });

  it("names a field from the version's own fields when the loaded catalog lacks it", () => {
    // The catalog is paged. A field past the loaded pages showed its raw id and no type:
    // on a deployed stack six of a platform block's fields read `fld-…`.
    const version = {
      ...DRAFT,
      fields: [{ fieldId: 'fld-far', name: 'label', required: false, tightenings: {} }],
      fieldSnapshot: [{ fieldId: 'fld-far', displayName: 'Label', type: 'text' }],
    } as BlockVersion;
    render(
      <DraftEditor block={BLOCK} draft={null} live={version} canEdit={false} canPublish={false} />
    );
    expect(screen.getByText('Label')).toBeInTheDocument();
    expect(screen.getByText('text · fld-far')).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: 'MAJORS.REFERENCE_NAME_FOR {"field":"Label"}' })
    ).toBeInTheDocument();
  });

  it('loads every page of the field catalog, so any field can be added', () => {
    fieldsQuery.current = () => ({
      data: { pages: [{ data: { items: FIELDS } }] },
      hasNextPage: true,
      isFetchingNextPage: false,
      fetchNextPage,
    });
    render(<DraftEditor block={BLOCK} draft={DRAFT} live={null} canEdit canPublish />);
    expect(fetchNextPage).toHaveBeenCalled();
  });

  it('does not ask for a page while one is loading or when none is left', () => {
    fieldsQuery.current = () => ({
      data: { pages: [{ data: { items: FIELDS } }] },
      hasNextPage: true,
      isFetchingNextPage: true,
      fetchNextPage,
    });
    render(<DraftEditor block={BLOCK} draft={DRAFT} live={null} canEdit canPublish />);
    expect(fetchNextPage).not.toHaveBeenCalled();
  });

  it('offers a source tag on a per-file block and a key rule on an entity block', () => {
    const { rerender } = render(
      <DraftEditor
        block={{ ...BLOCK, scope: 'representation' }}
        draft={DRAFT}
        live={null}
        canEdit
        canPublish
      />
    );
    expect(screen.getByRole('textbox', { name: 'DRAFT.SOURCE_TAG' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'DRAFT.KEY_RULE' })).not.toBeInTheDocument();
    rerender(
      <DraftEditor
        block={{ ...BLOCK, scope: 'entity' }}
        draft={DRAFT}
        live={null}
        canEdit
        canPublish
      />
    );
    expect(screen.getByRole('textbox', { name: 'DRAFT.KEY_RULE' })).toBeInTheDocument();
  });
});
