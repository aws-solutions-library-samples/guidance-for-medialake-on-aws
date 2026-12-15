import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  schema: null as unknown,
  types: [] as unknown[],
  create: vi.fn(),
  update: vi.fn(),
  upgrade: vi.fn(),
  schemaArgs: [] as unknown[][],
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/ui/primitives')>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('../../cover', () => ({ CoverPicker: () => <div data-testid="cover-picker" /> }));
vi.mock('../../api', () => ({
  useCollectionTypes: () => ({ data: m.types }),
  useCollectionTypeSchema: (...args: unknown[]) => {
    m.schemaArgs.push(args);
    return { data: m.schema };
  },
  useCreateCollection: () => ({ mutate: m.create, isPending: false }),
  useUpdateCollection: () => ({ mutate: m.update, isPending: false }),
  useUpgradeCollectionType: () => ({ mutate: m.upgrade, isPending: false }),
}));

import { ApiError } from '@/shared/api';
import { CollectionFormDialog } from '../CollectionFormDialog';
import { makeCollection } from '../../__tests__/fixtures';
import { toCollectionSummary } from '../../mappers/collectionSummary';

const blockSchema = {
  type: 'object',
  required: ['title'],
  properties: {
    title: { type: 'string', title: 'Title', minLength: 2 },
    year: { type: 'integer', title: 'Year' },
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  m.schemaArgs = [];
  m.schema = { typeId: 'voice', namespace: 'v', major: 1, schema: blockSchema };
  m.types = [
    { typeId: 'default', name: 'Default' },
    { typeId: 'voice', name: 'Voice', block: { namespace: 'v', major: 2 } },
  ];
});

const existing = (overrides = {}) =>
  toCollectionSummary(
    makeCollection({ typeId: 'voice', blockMajor: 1, metadata: { title: 'Old' }, ...overrides })
  );

describe('CollectionFormDialog metadata', () => {
  it('edits metadata through the type schema, against the collection major', async () => {
    const user = userEvent.setup();
    render(<CollectionFormDialog isOpen onClose={vi.fn()} collection={existing()} />);
    expect(m.schemaArgs[0]).toEqual(['voice', 1]);
    const title = screen.getByRole('textbox', { name: /Title/ });
    expect(title).toHaveValue('Old');
    await user.type(title, '!');
    await user.click(screen.getByTestId('collection-submit'));
    expect(m.update).toHaveBeenCalledWith(
      {
        id: 'c-1',
        data: expect.objectContaining({ expectedVersion: 3, metadata: { title: 'Old!' } }),
      },
      expect.anything()
    );
  });

  it('blocks the save and shows field errors that break the schema', async () => {
    const user = userEvent.setup();
    render(<CollectionFormDialog isOpen onClose={vi.fn()} collection={existing()} />);
    await user.clear(screen.getByRole('textbox', { name: /Title/ }));
    await user.click(screen.getByTestId('collection-submit'));
    expect(m.update).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('SCHEMA_FORM.ERRORS.REQUIRED');
  });

  it('shows the server metadata failures on their fields', async () => {
    const user = userEvent.setup();
    m.update.mockImplementation((_vars, options) =>
      options.onError(
        new ApiError({
          error: {
            code: 'METADATA_VALIDATION_FAILED',
            message: 'bad',
            details: { errors: [{ path: 'year', message: 'year must be 1900 or later' }] },
          },
          status: 400,
        } as never)
      )
    );
    render(<CollectionFormDialog isOpen onClose={vi.fn()} collection={existing()} />);
    await user.click(screen.getByTestId('collection-submit'));
    expect(await screen.findByText('year must be 1900 or later')).toBeInTheDocument();
  });

  it('sends the metadata on create and shows nothing for a type without a block', async () => {
    const user = userEvent.setup();
    const { unmount } = render(<CollectionFormDialog isOpen onClose={vi.fn()} />);
    await user.type(screen.getByTestId('collection-name-input'), 'Mine');
    await user.type(screen.getByRole('textbox', { name: /Title/ }), 'Hello');
    await user.click(screen.getByTestId('collection-submit'));
    expect(m.create).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'Mine', typeId: 'default', metadata: { title: 'Hello' } }),
      expect.anything()
    );
    unmount();

    m.schema = { typeId: 'default', schema: null };
    render(<CollectionFormDialog isOpen onClose={vi.fn()} />);
    expect(screen.queryByTestId('schema-form')).not.toBeInTheDocument();
  });

  it('offers the type upgrade only when the type has a newer major', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    m.upgrade.mockImplementation((_vars, options) => options.onSuccess());
    render(<CollectionFormDialog isOpen onClose={onClose} collection={existing()} />);
    await user.click(screen.getByTestId('collection-upgrade-type'));
    expect(m.upgrade).toHaveBeenCalledWith(
      { id: 'c-1', major: 2, expectedVersion: 3 },
      expect.anything()
    );
    expect(onClose).toHaveBeenCalled();
  });

  it('has no upgrade action when the collection is current', () => {
    render(
      <CollectionFormDialog isOpen onClose={vi.fn()} collection={existing({ blockMajor: 2 })} />
    );
    expect(screen.queryByTestId('collection-upgrade-type')).not.toBeInTheDocument();
  });
});
