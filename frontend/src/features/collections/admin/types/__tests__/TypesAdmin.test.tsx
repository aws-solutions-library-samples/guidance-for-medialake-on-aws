import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  types: [] as unknown[],
  create: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  can: vi.fn<(action: string, subject: string) => boolean>(() => true),
  blocks: [] as unknown[],
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: m.can }) }));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/ui/primitives')>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('../../../api', () => ({
  useCollectionTypes: () => ({ data: m.types, isLoading: false, isError: false }),
  useCreateCollectionType: () => ({ mutate: m.create, isPending: false }),
  useUpdateCollectionType: () => ({ mutate: m.update, isPending: false }),
  useDeleteCollectionType: () => ({ mutate: m.remove, isPending: false }),
}));
vi.mock('@/features/schema/api', () => ({
  useSchemaBlocksInfinite: () => ({
    data: { pages: [{ data: { items: m.blocks } }] },
    isError: false,
  }),
  useSchemaBlockByNamespace: (namespace: string) => {
    const block = (m.blocks as Array<{ namespace: string; blockId?: string }>).find(
      (candidate) => candidate.namespace === namespace
    );
    return { data: block ?? null, isSuccess: true };
  },
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    params,
    ...rest
  }: {
    children: React.ReactNode;
    params: { blockId: string };
    'aria-label'?: string;
  }) => (
    <a href={`/metadata/schema/blocks/${params.blockId}`} aria-label={rest['aria-label']}>
      {children}
    </a>
  ),
}));
vi.mock('@/features/pipelines/api', () => ({
  usePipelines: () => ({ data: [{ pipelineId: 'p-1', name: 'Export pipeline' }] }),
}));

import { ApiError } from '@/shared/api';
import { TypesAdminPage } from '../TypesAdminPage';

const base = {
  description: '',
  allowedItemKinds: [],
  allowedMediaTypes: [],
  noDuplicateAssets: false,
  versioned: false,
  actions: { toolbar: [], itemMenu: [], bulkBar: [] },
  version: 3,
  createdAt: '',
  createdBy: '',
  updatedAt: '',
  updatedBy: '',
};

beforeEach(() => {
  vi.clearAllMocks();
  m.can.mockReturnValue(true);
  m.types = [
    { ...base, typeId: 'default', name: 'Default', isSystem: true },
    { ...base, typeId: 'voice', name: 'Voice', isSystem: false },
  ];
  m.blocks = [
    { namespace: 'voice_ns', displayName: 'Voice block', latestMajor: 3, resolvableMajor: 2 },
  ];
});

describe('TypesAdminPage', () => {
  it('lists types, marks the system type and hides its delete', () => {
    render(<TypesAdminPage />);
    const rows = screen.getAllByTestId('type-row');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText('collections:TYPES_ADMIN.SYSTEM')).toBeInTheDocument();
    expect(within(rows[0]!).queryByTestId('type-delete')).not.toBeInTheDocument();
    expect(within(rows[1]!).getByTestId('type-delete')).toBeInTheDocument();
  });

  it("links a type's bound block to its schema page, and names a missing one", () => {
    m.blocks = [{ ...(m.blocks[0] as object), blockId: 'blk-voice' }];
    m.types = [
      {
        ...base,
        typeId: 'voice',
        name: 'Voice',
        isSystem: false,
        block: { namespace: 'voice_ns' },
      },
      { ...base, typeId: 'gone', name: 'Gone', isSystem: false, block: { namespace: 'old_ns' } },
    ];
    render(<TypesAdminPage />);
    const link = screen.getByRole('link', {
      name: 'collections:TYPES_ADMIN.OPEN_BLOCK:voice_ns',
    });
    expect(link).toHaveAttribute('href', '/metadata/schema/blocks/blk-voice');
    expect(
      screen.getByText('old_ns · collections:TYPES_ADMIN.BLOCK_NOT_FOUND')
    ).toBeInTheDocument();
  });

  it('hides write controls without the capabilities', () => {
    m.can.mockReturnValue(false);
    render(<TypesAdminPage />);
    expect(screen.queryByTestId('type-create')).not.toBeInTheDocument();
    expect(screen.queryByTestId('type-delete')).not.toBeInTheDocument();
  });

  it('creates a type with a block and an action, validating first', async () => {
    const user = userEvent.setup();
    render(<TypesAdminPage />);
    await user.click(screen.getByTestId('type-create'));
    await user.click(screen.getByTestId('type-submit'));
    expect(m.create).not.toHaveBeenCalled();
    expect(screen.getAllByRole('alert').length).toBeGreaterThan(0);

    await user.type(screen.getByTestId('type-id'), 'film');
    await user.type(screen.getByTestId('type-name'), 'Film');
    await user.type(screen.getByTestId('type-media-types'), 'Video, Audio');
    await user.click(
      screen.getByRole('checkbox', { name: 'collections:TYPES_ADMIN.ITEM_KIND.ASSET' })
    );
    await user.click(screen.getByRole('button', { name: /TYPES_ADMIN.FIELDS.BLOCK_NAMESPACE/ }));
    await user.click(await screen.findByRole('option', { name: /Voice block/ }));

    await user.click(screen.getByTestId('action-add-toolbar'));
    await user.type(screen.getByTestId('action-id'), 'export');
    await user.type(screen.getByTestId('action-label'), 'Export');
    await user.click(screen.getByRole('button', { name: /TYPES_ADMIN.ACTIONS.PIPELINE\b/ }));
    await user.click(await screen.findByRole('option', { name: 'Export pipeline' }));
    await user.click(screen.getByTestId('type-submit'));

    expect(m.create).toHaveBeenCalledTimes(1);
    expect(m.create.mock.calls[0]![0]).toMatchObject({
      typeId: 'film',
      name: 'Film',
      allowedItemKinds: ['asset'],
      allowedMediaTypes: ['video', 'audio'],
      block: { namespace: 'voice_ns' },
      actions: {
        toolbar: [
          {
            id: 'export',
            label: 'Export',
            requires: 'collections:read',
            target: { kind: 'pipeline', pipelineId: 'p-1', input: 'collection' },
          },
        ],
        itemMenu: [],
        bulkBar: [],
      },
    });
  });

  it('shows the API validation error as written', async () => {
    const user = userEvent.setup();
    m.update.mockImplementation((_vars, options) =>
      options.onError(new Error('actions.toolbar[0].id: must be a lowercase slug'))
    );
    render(<TypesAdminPage />);
    await user.click(within(screen.getAllByTestId('type-row')[1]!).getByTestId('type-edit'));
    await user.click(screen.getByTestId('type-submit'));
    expect(m.update).toHaveBeenCalledWith(
      { id: 'voice', data: expect.objectContaining({ expectedVersion: 3 }) },
      expect.anything()
    );
    expect(await screen.findByTestId('type-server-error')).toHaveTextContent(
      'actions.toolbar[0].id: must be a lowercase slug'
    );
  });

  it('opens a system type read-only without a save button', async () => {
    const user = userEvent.setup();
    render(<TypesAdminPage />);
    await user.click(within(screen.getAllByTestId('type-row')[0]!).getByTestId('type-edit'));
    expect(screen.getByTestId('type-system-note')).toBeInTheDocument();
    expect(screen.getByTestId('type-name')).toBeDisabled();
    expect(screen.queryByTestId('type-submit')).not.toBeInTheDocument();
  });

  it('adds, reorders, removes and caps actions per slot', async () => {
    const user = userEvent.setup();
    render(<TypesAdminPage />);
    await user.click(screen.getByTestId('type-create'));
    const add = screen.getByTestId('action-add-bulkBar');
    await user.click(add);
    await user.click(add);
    const ids = () => screen.getAllByTestId('action-id');
    await user.type(ids()[0]!, 'one');
    await user.type(ids()[1]!, 'two');
    await user.click(screen.getAllByTestId('action-down')[0]!);
    expect(ids().map((input) => (input as HTMLInputElement).value)).toEqual(['two', 'one']);
    await user.click(screen.getAllByTestId('action-remove')[0]!);
    expect(ids()).toHaveLength(1);
    for (let i = 0; i < 9; i++) await user.click(add);
    expect(add).toBeDisabled();
    expect(screen.getByTestId('action-limit-bulkBar')).toBeInTheDocument();
  });

  it('deletes a type and explains the in-use refusal', async () => {
    const user = userEvent.setup();
    m.remove.mockImplementation((_id, options) =>
      options.onError(
        new ApiError({
          error: { code: 'COLLECTION_TYPE_IN_USE', message: 'in use' },
          status: 409,
        } as never)
      )
    );
    render(<TypesAdminPage />);
    await user.click(screen.getByTestId('type-delete'));
    await user.click(screen.getByTestId('type-delete-confirm'));
    expect(m.remove).toHaveBeenCalledWith('voice', expect.anything());
    await waitFor(() =>
      expect(screen.getByTestId('type-delete-error')).toHaveTextContent(
        'collections:TYPES_ADMIN.DELETE_IN_USE'
      )
    );
  });
});
