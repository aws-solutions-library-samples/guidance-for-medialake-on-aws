/**
 * Create Block: a scope pick, a plane only for asset scope, "variant of" for a segment block,
 * applies-to by scope and the namespace rule each scope has on the server.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const SEGMENT_BLOCKS = [
  { blockId: 'blk-tx', namespace: 'speech.transcript', displayName: 'Transcript' },
  {
    blockId: 'blk-tx2',
    namespace: 'speech.transcript-alt',
    displayName: 'Alt',
    variantOf: { blockId: 'blk-tx', method: 'x' },
  },
];
vi.mock('../../api', () => ({
  useSchemaBlocksInfinite: () => ({ data: { pages: [{ data: { items: SEGMENT_BLOCKS } }] } }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return {
    ...actual,
    // A native select, so the test picks an option without driving a popover.
    Select: ({
      label,
      items,
      selectedKey,
      onSelectionChange,
    }: {
      label: string;
      items: Array<{ id: string; label: string }>;
      selectedKey: string | null;
      onSelectionChange: (key: string | null) => void;
    }) => (
      <select
        aria-label={label}
        value={selectedKey ?? ''}
        onChange={(e) => onSelectionChange(e.target.value || null)}
      >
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

import { CreateBlockDialog } from '../CreateBlockDialog';

function renderDialog(error?: string) {
  const onSubmit = vi.fn();
  render(
    <CreateBlockDialog
      isOpen
      onClose={vi.fn()}
      onSubmit={onSubmit}
      isPending={false}
      error={error}
    />
  );
  return onSubmit;
}

const namespaceInput = () => screen.getByRole('textbox', { name: 'BLOCKS.FIELD_NAMESPACE' });
const nameInput = () => screen.getByRole('textbox', { name: 'BLOCKS.FIELD_DISPLAY_NAME' });

describe('CreateBlockDialog', () => {
  it('creates an asset block with media types', async () => {
    const onSubmit = renderDialog();
    await userEvent.type(namespaceInput(), 'acme.editorial');
    await userEvent.type(nameInput(), 'Editorial');
    await userEvent.click(screen.getByRole('checkbox', { name: 'BLOCKS.MEDIA_VIDEO' }));
    await userEvent.click(screen.getByText('BLOCKS.CREATE_SUBMIT'));
    expect(onSubmit).toHaveBeenCalledWith({
      namespace: 'acme.editorial',
      plane: 'asset',
      scope: 'asset',
      displayName: 'Editorial',
      appliesTo: ['video'],
    });
  });

  it('offers the plane only for asset scope and a variant only on the segment plane', async () => {
    renderDialog();
    expect(screen.getByLabelText('BLOCKS.FIELD_PLANE')).toBeInTheDocument();
    expect(screen.queryByLabelText('BLOCKS.FIELD_VARIANT_OF')).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_PLANE'), 'segment');
    const variant = screen.getByLabelText('BLOCKS.FIELD_VARIANT_OF');
    // A variant names a canonical lane, never another variant.
    expect(variant.querySelectorAll('option')).toHaveLength(2);
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_SCOPE'), 'relationship');
    expect(screen.queryByLabelText('BLOCKS.FIELD_PLANE')).not.toBeInTheDocument();
    expect(screen.getByText('BLOCKS.APPLIES_TO_NONE_HINT')).toBeInTheDocument();
  });

  it('sends a segment variant with its method', async () => {
    const onSubmit = renderDialog();
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_PLANE'), 'segment');
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_VARIANT_OF'), 'blk-tx');
    await userEvent.type(namespaceInput(), 'speech.transcript-fast');
    await userEvent.type(nameInput(), 'Fast');
    const submit = screen.getByText('BLOCKS.CREATE_SUBMIT').closest('button')!;
    expect(submit).toBeDisabled(); // no method yet
    await userEvent.type(
      screen.getByRole('textbox', { name: 'BLOCKS.FIELD_VARIANT_METHOD' }),
      'fast'
    );
    await userEvent.click(submit);
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      plane: 'segment',
      variantOf: { blockId: 'blk-tx', method: 'fast' },
    });
  });

  it('applies the ontology rule to a type and the extension rule to an extension', async () => {
    const onSubmit = renderDialog();
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_SCOPE'), 'entity');
    await userEvent.type(namespaceInput(), 'acme.credits');
    await userEvent.type(nameInput(), 'Credits');
    expect(
      screen.getByText('BLOCKS.NAMESPACE_INVALID_ONTOLOGY {"scope":"entity"}')
    ).toBeInTheDocument();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'BLOCKS.FIELD_APPLIES_TO_ENTITY_TYPES' }),
      'person, production-location'
    );
    expect(screen.getByText('BLOCKS.APPLIES_TO_EXTENSION_HINT')).toBeInTheDocument();
    await userEvent.click(screen.getByText('BLOCKS.CREATE_SUBMIT'));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      scope: 'entity',
      namespace: 'acme.credits',
      appliesTo: ['person', 'production-location'],
    });
  });

  it('refuses a purpose the server would refuse', async () => {
    renderDialog();
    await userEvent.selectOptions(screen.getByLabelText('BLOCKS.FIELD_SCOPE'), 'representation');
    await userEvent.type(
      screen.getByRole('textbox', { name: 'BLOCKS.FIELD_APPLIES_TO_PURPOSES' }),
      'master/video, banana/x'
    );
    expect(screen.getByText('BLOCKS.APPLIES_TO_INVALID {"values":"banana/x"}')).toBeInTheDocument();
  });

  it("shows the server's refusal", () => {
    renderDialog('namespace acme.x is taken (SCHEMA-043)');
    expect(screen.getByRole('alert')).toHaveTextContent('namespace acme.x is taken (SCHEMA-043)');
  });
});
