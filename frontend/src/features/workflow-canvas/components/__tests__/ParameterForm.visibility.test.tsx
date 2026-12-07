import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ParameterFormHarness as NodeForm } from '../node-panel/__tests__/parameterFormHarness';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';

const fields = [
  {
    name: 'mode',
    type: 'select',
    label: 'Operation',
    required: true,
    options: [
      { value: 'promote', label: 'Promote' },
      { value: 'derive', label: 'Derive' },
    ],
  },
  {
    name: 'outputStructure',
    type: 'text',
    label: 'Output structure',
    required: false,
    visibleWhen: { field: 'mode', equals: 'derive' },
  },
] as unknown as NodeFieldDescriptor[];

describe('ParameterForm visibleWhen', () => {
  it('hides a field whose visibleWhen predicate is unmet (mode=promote)', () => {
    render(<NodeForm fields={fields} defaultValues={{ mode: 'promote' }} onSubmit={() => {}} />);
    expect(screen.queryByText('Output structure')).toBeNull();
  });

  it('shows the field when the predicate is met (mode=derive)', () => {
    render(<NodeForm fields={fields} defaultValues={{ mode: 'derive' }} onSubmit={() => {}} />);
    expect(screen.getByRole('textbox', { name: 'Output structure' })).toBeInTheDocument();
  });
});
