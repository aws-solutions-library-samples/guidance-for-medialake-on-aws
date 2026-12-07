/**
 * Every declared field type renders a real control.
 *
 * Six of the types in `FieldType` — color, file, code, variable, conditional and
 * keyvalue — fell through to an "unsupported field type" chip. `keyvalue` is not
 * hypothetical: five shipped nodes declare one (analyze-image.slots,
 * analyze-text.slots, generate-text.slots, send-email.attachments,
 * store-embeddings.metadata), so those fields could only be set by hand-editing
 * the pipeline JSON.
 *
 * The second renderer that used to sit in `components/fields/FieldRenderer.tsx`
 * is deleted; it was unreachable (nothing imported it outside its own cycle) and
 * its array / nested-form / code / keyvalue / conditional cases were placeholder
 * strings rather than implementations. These rows pin the surviving renderer
 * against the union it has to satisfy, so a type cannot silently regress to a
 * chip again.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ParameterFormHarness as NodeForm } from '../components/node-panel/__tests__/parameterFormHarness';
import type { FieldType, NodeFieldDescriptor } from '../api/nodeTypes';

// Monaco is lazy and ~2.7 MB; the `code` case only needs to prove it reaches the
// shared editor with the manifest's language.
const editorProps = vi.hoisted(() => ({ language: '', ariaLabel: '', ariaDescribedBy: '' }));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: (props: { language?: string; ariaLabel?: string; ariaDescribedBy?: string }) => {
    editorProps.language = props.language ?? '';
    editorProps.ariaLabel = props.ariaLabel ?? '';
    editorProps.ariaDescribedBy = props.ariaDescribedBy ?? '';
    return <div data-testid="code-editor" />;
  },
  JsonEditor: () => <div data-testid="json-editor" />,
}));

const field = (over: Partial<NodeFieldDescriptor> & { type: FieldType; name: string }) =>
  ({
    label: over.name,
    required: false,
    ...over,
  }) as unknown as NodeFieldDescriptor;

const renderForm = (fields: NodeFieldDescriptor[], defaults: Record<string, unknown> = {}) => {
  const onSubmit = vi.fn();
  render(<NodeForm fields={fields} defaultValues={defaults} onSubmit={onSubmit} />);
  return { onSubmit };
};

const UNSUPPORTED = /unsupported field type/i;

describe('no declared field type renders as unsupported', () => {
  // Every type the union declares, with the shape its descriptor requires.
  const everyType: NodeFieldDescriptor[] = [
    field({ name: 'a_text', type: 'text' }),
    field({ name: 'a_textarea', type: 'textarea' }),
    field({ name: 'a_number', type: 'number' }),
    field({
      name: 'a_select',
      type: 'select',
      options: [
        { value: 'x', label: 'X' },
        { value: 'y', label: 'Y' },
      ],
    } as never),
    field({
      name: 'a_multiselect',
      type: 'multiselect',
      options: [{ value: 'x', label: 'X' }],
    } as never),
    field({ name: 'a_boolean', type: 'boolean' }),
    field({ name: 'a_slider', type: 'slider', min: 0, max: 10, step: 1 } as never),
    field({ name: 'a_color', type: 'color' }),
    field({ name: 'a_file', type: 'file' }),
    field({ name: 'a_json', type: 'json' }),
    field({ name: 'a_code', type: 'code', language: 'python' } as never),
    field({ name: 'a_variable', type: 'variable' }),
    field({ name: 'a_keyvalue', type: 'keyvalue' }),
    field({
      name: 'a_group',
      type: 'group',
      children: [field({ name: 'child', type: 'text' })],
    } as never),
    field({
      name: 'a_conditional',
      type: 'conditional',
      condition: {},
      thenFields: [field({ name: 'then_child', type: 'text' })],
      elseFields: [],
    } as never),
  ];

  it('renders no unsupported chip for any declared type', () => {
    renderForm(everyType, { a_keyvalue: {} });
    expect(screen.queryByText(UNSUPPORTED)).not.toBeInTheDocument();
  });
});

describe('keyvalue field', () => {
  const kv = [field({ name: 'metadata', type: 'keyvalue', label: 'Metadata' })];

  it('renders existing entries as editable rows', () => {
    renderForm(kv, { metadata: { owner: 'ops', tier: 'gold' } });

    expect(screen.getByRole('textbox', { name: 'Key 1' })).toHaveValue('owner');
    expect(screen.getByRole('textbox', { name: 'Value 1' })).toHaveValue('ops');
    expect(screen.getByRole('textbox', { name: 'Key 2' })).toHaveValue('tier');
    expect(screen.getByRole('textbox', { name: 'Value 2' })).toHaveValue('gold');
  });

  it('commits an object, not a string', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm(kv, { metadata: {} });

    await user.click(screen.getByRole('button', { name: /add entry/i }));
    await user.type(screen.getByRole('textbox', { name: 'Key 1' }), 'owner');
    await user.type(screen.getByRole('textbox', { name: 'Value 1' }), 'ops');
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0].metadata).toEqual({ owner: 'ops' });
  });

  it('removes an entry', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm(kv, { metadata: { owner: 'ops', tier: 'gold' } });

    await user.click(screen.getByRole('button', { name: /remove entry owner/i }));
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0].metadata).toEqual({ tier: 'gold' });
  });

  it('warns on a duplicate key and keeps the first', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm(kv, { metadata: { owner: 'ops' } });

    await user.click(screen.getByRole('button', { name: /add entry/i }));
    await user.type(screen.getByRole('textbox', { name: 'Key 2' }), 'owner');
    await user.type(screen.getByRole('textbox', { name: 'Value 2' }), 'second');

    // Both rows carry the warning — the pair is the problem, not one of them.
    expect(screen.getAllByText(/duplicate key/i)).toHaveLength(2);
    await user.click(screen.getByRole('button', { name: /submit/i }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    // An object cannot hold both; the first entry stands rather than the last
    // silently winning.
    expect(onSubmit.mock.calls[0]![0].metadata).toEqual({ owner: 'ops' });
  });

  it('keeps a half-typed row instead of dropping it', async () => {
    const user = userEvent.setup();
    renderForm(kv, { metadata: {} });

    await user.click(screen.getByRole('button', { name: /add entry/i }));
    // A value with no key yet is not committable, but the row must survive —
    // deriving rows from the committed object on every keystroke would lose it.
    await user.type(screen.getByRole('textbox', { name: 'Value 1' }), 'orphan');
    expect(screen.getByRole('textbox', { name: 'Value 1' })).toHaveValue('orphan');
  });
});

describe('code field', () => {
  it('uses the manifest language and names the editor', () => {
    renderForm([
      field({ name: 'script', type: 'code', label: 'Script', language: 'python' } as never),
    ]);

    expect(screen.getByTestId('code-editor')).toBeInTheDocument();
    expect(editorProps.language).toBe('python');
    expect(editorProps.ariaLabel).toBe('Script');
  });
});

describe('color field', () => {
  it('offers a swatch and a hex input that agree', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([field({ name: 'accent', type: 'color', label: 'Accent' })], {
      accent: '#112233',
    });

    expect(screen.getByRole('textbox', { name: 'Accent' })).toHaveValue('#112233');
    await user.clear(screen.getByRole('textbox', { name: 'Accent' }));
    await user.type(screen.getByRole('textbox', { name: 'Accent' }), '#445566');
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0].accent).toBe('#445566');
  });
});

describe('variable field', () => {
  it('teaches the expression syntax through the placeholder', () => {
    renderForm([field({ name: 'asset', type: 'variable', label: 'Asset' })]);
    expect(screen.getByRole('textbox', { name: 'Asset' })).toHaveAttribute(
      'placeholder',
      expect.stringContaining('{{')
    );
  });
});

describe('conditional field', () => {
  const conditional = (over: Record<string, unknown> = {}) => [
    field({ name: 'mode', type: 'text', label: 'Mode' }),
    field({
      name: 'branch',
      type: 'conditional',
      label: 'Branch',
      condition: { mode: 'advanced' },
      thenFields: [field({ name: 'advanced_opt', type: 'text', label: 'Advanced Option' })],
      elseFields: [field({ name: 'basic_opt', type: 'text', label: 'Basic Option' })],
      ...over,
    } as never),
  ];

  it('renders the then-branch when the condition holds', () => {
    renderForm(conditional(), { mode: 'advanced' });
    expect(screen.getByRole('textbox', { name: 'Advanced Option' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Basic Option' })).not.toBeInTheDocument();
  });

  it('renders the else-branch when it does not', () => {
    renderForm(conditional(), { mode: 'basic' });
    expect(screen.getByRole('textbox', { name: 'Basic Option' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Advanced Option' })).not.toBeInTheDocument();
  });

  it('shows the primary branch for an empty condition rather than nothing', () => {
    // A malformed descriptor must not leave a blank panel.
    renderForm(conditional({ condition: {} }), {});
    expect(screen.getByRole('textbox', { name: 'Advanced Option' })).toBeInTheDocument();
  });

  it('commits a branch child at the top level', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm(conditional(), { mode: 'advanced' });

    await user.type(screen.getByRole('textbox', { name: 'Advanced Option' }), 'on');
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0].advanced_opt).toBe('on');
  });
});

describe('select field', () => {
  const sel = [
    field({
      name: 'model',
      type: 'select',
      label: 'Model',
      options: [
        { value: 'fal/fal-ai/wizper', label: 'Whisper v3 (fal)' },
        { value: 'fal/fal-ai/cohere-transcribe', label: 'Cohere (fal)' },
      ],
    } as never),
  ];

  it('shows the label of a listed value', () => {
    renderForm(sel, { model: 'fal/fal-ai/wizper' });
    expect(screen.getByRole('button', { name: /Model/, expanded: false })).toHaveTextContent(
      'Whisper v3 (fal)'
    );
  });

  it('shows a value the list does not contain, rather than looking unset', () => {
    // A preset or template may set any model the catalog knows.
    renderForm(sel, { model: 'aws-transcribe/batch' });
    expect(screen.getByRole('button', { name: /Model/, expanded: false })).toHaveTextContent(
      'aws-transcribe/batch'
    );
  });
});
