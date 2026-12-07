/**
 * FieldControl's contract with the node settings panel's parameter box:
 * inside a box the field's own label is not shown but stays its accessible name, its
 * description and error text are not rendered (the box shows them), the box's ids join
 * `aria-describedby`, and `focus()` lands on the field's first focusable element.
 *
 * Reference fields that fetch their options (model, agent, prompt, integration) are
 * covered through the ParameterForm suites; these rows cover the types that render locally.
 */

import { createRef } from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FieldType, NodeFieldDescriptor } from '../../api/nodeTypes';
import { FieldControl, type FieldControlHandle } from '../FieldControl';

vi.mock('@/shared/components/editor', () => ({
  CodeEditor: (props: { ariaLabel?: string }) => (
    <textarea data-testid="code-editor" aria-label={props.ariaLabel} />
  ),
  JsonEditor: () => <textarea data-testid="json-editor" />,
}));

const t = (key: string) => key;

const field = (over: Partial<NodeFieldDescriptor> & { type: FieldType; name: string }) =>
  ({
    label: `Label ${over.name}`,
    description: `Help for ${over.name}`,
    required: false,
    ...over,
  }) as unknown as NodeFieldDescriptor;

function renderControl(
  descriptor: NodeFieldDescriptor,
  props: { renderLabel?: boolean; value?: unknown; error?: string } = {}
) {
  const ref = createRef<FieldControlHandle>();
  const utils = render(
    <>
      <p id="box-help">box help</p>
      <FieldControl
        field={descriptor}
        value={props.value}
        onChange={() => {}}
        onSetField={() => {}}
        onSetFields={() => {}}
        allValues={{}}
        error={props.error}
        touched={!!props.error}
        renderLabel={props.renderLabel}
        describedBy="box-help"
        controlRef={ref}
        t={t}
      />
    </>
  );
  return { ref, ...utils };
}

// Types whose control is a named textbox-like input.
const TEXTBOXES: [string, NodeFieldDescriptor, string][] = [
  ['text', field({ name: 'a_text', type: 'text' }), 'textbox'],
  ['textarea', field({ name: 'a_textarea', type: 'textarea' }), 'textbox'],
  ['number', field({ name: 'a_number', type: 'number' }), 'spinbutton'],
];

describe('inside a parameter box (renderLabel false)', () => {
  it.each(TEXTBOXES)('%s keeps its label as the accessible name', (_type, descriptor, role) => {
    renderControl(descriptor, { renderLabel: false });
    expect(screen.getByRole(role, { name: descriptor.label })).toBeInTheDocument();
  });

  it.each(TEXTBOXES)('%s renders no description and no error text', (_type, descriptor) => {
    renderControl(descriptor, { renderLabel: false, error: 'Required' });
    expect(screen.queryByText(descriptor.description!)).not.toBeInTheDocument();
    expect(screen.queryByText('Required')).not.toBeInTheDocument();
  });

  it.each(TEXTBOXES)(
    '%s is described by the box, and only by the box',
    (_type, descriptor, role) => {
      renderControl(descriptor, { renderLabel: false, error: 'Required' });
      expect(screen.getByRole(role).getAttribute('aria-describedby')).toBe('box-help');
    }
  );

  it('a boolean is named by its label without rendering it', () => {
    renderControl(field({ name: 'a_bool', type: 'boolean' }), { renderLabel: false });
    expect(screen.getByRole('checkbox', { name: 'Label a_bool' })).toBeInTheDocument();
    expect(screen.queryByText('Label a_bool')).not.toBeInTheDocument();
  });

  it('a select keeps its name', () => {
    renderControl(
      field({
        name: 'a_select',
        type: 'select',
        options: [
          { value: 'x', label: 'X' },
          { value: 'y', label: 'Y' },
        ],
      } as never),
      { renderLabel: false, value: 'x' }
    );
    expect(screen.getByRole('button', { name: /Label a_select/ })).toBeInTheDocument();
  });

  it('a slider keeps its name', () => {
    renderControl(field({ name: 'a_slider', type: 'slider', min: 0, max: 10, step: 1 } as never), {
      renderLabel: false,
      value: 3,
    });
    expect(screen.getByRole('slider', { name: /Label a_slider/ })).toBeInTheDocument();
  });

  it('marks the wrapper with the field path so the panel can find it', () => {
    const { container } = renderControl(field({ name: 'a_text', type: 'text' }), {
      renderLabel: false,
    });
    expect(container.querySelector('[data-field-control="a_text"]')).not.toBeNull();
  });
});

describe('outside a box (renderLabel default)', () => {
  it.each(TEXTBOXES)('%s shows its description and error', (_type, descriptor, role) => {
    renderControl(descriptor, { error: 'Required' });
    expect(screen.getByText(descriptor.description!)).toBeInTheDocument();
    expect(screen.getByText('Required')).toBeInTheDocument();
    const describedBy = screen.getByRole(role).getAttribute('aria-describedby') ?? '';
    // Its own description and error first, then the caller's ids.
    expect(describedBy.split(' ')).toHaveLength(3);
    expect(describedBy.endsWith('box-help')).toBe(true);
  });

  it('a boolean shows its label', () => {
    renderControl(field({ name: 'a_bool', type: 'boolean' }));
    expect(screen.getByText('Label a_bool')).toBeInTheDocument();
  });
});

describe('focus()', () => {
  it.each([
    ['text', field({ name: 'a_text', type: 'text' }), 'textbox'],
    ['number', field({ name: 'a_number', type: 'number' }), 'spinbutton'],
    ['boolean', field({ name: 'a_bool', type: 'boolean' }), 'checkbox'],
  ] as const)('moves focus into a %s field', (_type, descriptor, role) => {
    const { ref } = renderControl(descriptor, { renderLabel: false });
    ref.current!.focus();
    expect(screen.getByRole(role)).toHaveFocus();
  });

  it('lands on the first row of a key-value list', () => {
    const { ref } = renderControl(field({ name: 'a_kv', type: 'keyvalue' }), {
      renderLabel: false,
      value: { first: 'one', second: 'two' },
    });
    ref.current!.focus();
    expect(document.activeElement).toBe(screen.getAllByRole('textbox')[0]);
  });

  it('is a no-op on a field with nothing focusable', () => {
    const { ref } = renderControl(field({ name: 'a_bool', type: 'boolean' }), {
      renderLabel: false,
    });
    screen.getByRole('checkbox').closest('[data-field-control]')!.innerHTML = '';
    expect(() => ref.current!.focus()).not.toThrow();
  });
});

describe('group children', () => {
  it('a group inside a box keeps its children labelled and described', () => {
    renderControl(
      field({
        name: 'processor',
        type: 'group',
        children: [field({ name: 'node_instance_id', type: 'text' })],
      } as never),
      { renderLabel: false, value: {} }
    );
    expect(screen.getByRole('textbox', { name: 'Label node_instance_id' })).toBeInTheDocument();
    expect(screen.getByText('Help for node_instance_id')).toBeInTheDocument();
    expect(screen.queryByText('Help for processor')).not.toBeInTheDocument();
  });
});
