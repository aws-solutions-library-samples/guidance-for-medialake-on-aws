/**
 * NodeFaceParams tests.
 *
 * - Only `face: true` fields render as chips (config panel keeps the rest).
 * - Chips are compact value chips, focusable in DOM order.
 * - A chip commit flows through the same onCommit write path as the panel.
 * - Values truncate gracefully; full values exposed via title.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen, fireEvent } from '@testing-library/react';
// The chip resolves API-sourced select labels through React Query, so it needs
// the providers the app gives it.
import { renderWithProviders as render } from '@/test/utils';
import { NodeFaceParams, chipValueLabel } from '../components/NodeFaceParams';
import type { NodeFieldDescriptor, TextFieldDescriptor } from '../api/nodeTypes';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      // One real translation, for the label a manifest gives as a key.
      key === 'CONDITIONAL_BRANCH.FIELD.LABEL'
        ? 'Branch Rules'
        : opts?.label
          ? `${key}:${opts.label}`
          : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));

// The reference pickers pull React Query hooks — stub them out; these
// field types are exercised by their own component tests.
vi.mock('../components/fields/ModelReferenceField', () => ({
  ModelReferenceField: () => null,
}));
vi.mock('../components/fields/PromptReferenceField', () => ({
  PromptReferenceField: () => null,
}));
vi.mock('../components/fields/IntegrationReferenceField', () => ({
  IntegrationReferenceField: () => null,
}));

function textField(name: string, face: boolean): TextFieldDescriptor {
  return {
    name,
    type: 'text',
    label: name,
    required: false,
    face,
  };
}

describe('NodeFaceParams', () => {
  it('renders only face: true fields as chips', () => {
    const fields: NodeFieldDescriptor[] = [
      textField('prompt', true),
      textField('hidden_param', false),
      textField('style', true),
    ];
    render(
      <NodeFaceParams
        fields={fields}
        fieldValues={{ prompt: 'a cat', hidden_param: 'x', style: 'cinematic' }}
        onCommit={vi.fn()}
      />
    );
    expect(screen.getByText('prompt')).toBeTruthy();
    expect(screen.getByText('style')).toBeTruthy();
    expect(screen.queryByText('hidden_param')).toBeNull();
  });

  it('translates a label a manifest gives as a workflows key', () => {
    // conditional-branch declares `label: "WORKFLOWS.CONDITIONAL_BRANCH.FIELD.LABEL"`.
    // The settings form draws that field itself; the chip printed the raw key.
    const fields: NodeFieldDescriptor[] = [
      { ...textField('branches', true), label: 'WORKFLOWS.CONDITIONAL_BRANCH.FIELD.LABEL' },
      // A key nothing translates is left as written rather than blanked.
      { ...textField('other', true), label: 'WORKFLOWS.NOT.A.REAL.KEY' },
    ];
    render(
      <NodeFaceParams
        fields={fields}
        fieldValues={{ branches: 'x', other: 'y' }}
        onCommit={vi.fn()}
      />
    );
    expect(screen.getByText('Branch Rules')).toBeTruthy();
    expect(screen.queryByText('WORKFLOWS.CONDITIONAL_BRANCH.FIELD.LABEL')).toBeNull();
    expect(screen.getByText('WORKFLOWS.NOT.A.REAL.KEY')).toBeTruthy();
  });

  it('renders nothing when no field declares face: true', () => {
    const { container } = render(
      <NodeFaceParams fields={[textField('a', false)]} fieldValues={{}} onCommit={vi.fn()} />
    );
    expect(container.firstChild).toBeNull();
  });

  it('opens the popover editor on chip click and commits through onCommit', async () => {
    const onCommit = vi.fn();
    render(
      <NodeFaceParams
        fields={[textField('prompt', true)]}
        fieldValues={{ prompt: 'old value' }}
        onCommit={onCommit}
      />
    );

    // Click the chip → popover opens with the text editor.
    fireEvent.click(screen.getByRole('button', { name: /FACE_PARAM_EDIT/ }));
    const input = await screen.findByDisplayValue('old value');
    fireEvent.change(input, { target: { value: 'new value' } });

    // Enter commits (single write path).
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onCommit).toHaveBeenCalledWith('prompt', 'new value');
  });

  it('shows no chip for a field with no value', () => {
    const { container } = render(
      <NodeFaceParams
        fields={[textField('prompt', true), textField('list', true)]}
        fieldValues={{ prompt: '  ', list: [] }}
        onCommit={vi.fn()}
      />
    );
    expect(container.firstChild).toBeNull();
  });

  it('caps the chips and folds the rest into one that opens the settings', () => {
    const onOpenSettings = vi.fn();
    const names = ['a', 'b', 'c', 'd', 'e', 'f'];
    render(
      <NodeFaceParams
        fields={names.map((n) => textField(n, true))}
        fieldValues={Object.fromEntries(names.map((n) => [n, 'v']))}
        onCommit={vi.fn()}
        onOpenSettings={onOpenSettings}
      />
    );
    expect(screen.getByText('d')).toBeTruthy();
    expect(screen.queryByText('e')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'CANVAS.FACE_PARAM_MORE_LABEL' }));
    expect(onOpenSettings).toHaveBeenCalled();
  });
});

describe('chipValueLabel', () => {
  const field = textField('x', true);

  it('truncates long strings with an ellipsis', () => {
    const long = 'a'.repeat(50);
    const label = chipValueLabel(field, long);
    expect(label).toMatch(/…$/);
    expect(label!.length).toBeLessThan(25);
  });

  it('renders booleans as on/off and numbers as-is', () => {
    expect(chipValueLabel(field, true)).toBe('on');
    expect(chipValueLabel(field, false)).toBe('off');
    expect(chipValueLabel(field, 1024)).toBe('1024');
  });

  it('returns null for unset values', () => {
    expect(chipValueLabel(field, undefined)).toBeNull();
    expect(chipValueLabel(field, null)).toBeNull();
    expect(chipValueLabel(field, '')).toBeNull();
  });

  it('summarizes tagged references by their friendliest id', () => {
    expect(chipValueLabel(field, { kind: 'alias', aliasId: 'fast-image' })).toBe('fast-image');
  });

  // Regression: the option lookup used to sit AFTER the `typeof value === 'string'`
  // branch, so it was unreachable for every select and the face showed the raw
  // enum value to operators instead of the friendly label.
  describe('select fields resolve the friendly option label', () => {
    const selectField = {
      name: 'purpose',
      type: 'select' as const,
      label: 'Representation',
      required: false,
      face: true,
      options: [
        { value: 'proxy/viewing', label: 'Viewing proxy' },
        { value: 'stem/audio', label: 'Audio stem' },
      ],
    };

    it('shows the label, not the stored enum value', () => {
      expect(chipValueLabel(selectField, 'proxy/viewing')).toBe('Viewing proxy');
      expect(chipValueLabel(selectField, 'stem/audio')).toBe('Audio stem');
    });

    it('falls back to the raw value when no option matches', () => {
      expect(chipValueLabel(selectField, 'tenant_custom')).toBe('tenant_custom');
    });

    it('matches loosely, since the API stringifies numeric option values', () => {
      const numeric = {
        ...selectField,
        name: 'sample_rate',
        options: [
          { value: 48000 as unknown as string, label: '48 kHz' },
          { value: 44100 as unknown as string, label: '44.1 kHz' },
        ],
      };
      expect(chipValueLabel(numeric, '48000')).toBe('48 kHz');
      expect(chipValueLabel(numeric, 44100)).toBe('44.1 kHz');
    });

    it('still truncates an over-long option label', () => {
      const long = {
        ...selectField,
        options: [{ value: 'proxy/viewing', label: 'A'.repeat(40) }],
      };
      const label = chipValueLabel(long, 'proxy/viewing');
      expect(label).toMatch(/…$/);
      expect(label!.length).toBeLessThan(25);
    });
  });
});
