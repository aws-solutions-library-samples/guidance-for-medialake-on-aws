/**
 * TriggerForm — field rendering and the submitted value shape.
 *
 * The multiselect field is what lets a pipeline ask for several aspect ratios
 * at once: it renders a checkbox per option, submits a string array, and counts
 * an empty selection as missing when the field is required.
 */

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import { TriggerForm } from '../TriggerForm';
import type { TriggerFormField } from '../../types';

const RATIOS: TriggerFormField = {
  name: 'aspect_ratios',
  type: 'multiselect',
  label: 'Aspect ratios',
  required: true,
  defaultValue: ['9x16'],
  options: [
    { value: '9x16', label: '9:16 vertical' },
    { value: '1x1', label: '1:1 square' },
    { value: '16x9', label: '16:9 landscape' },
  ],
};

const FRAMING: TriggerFormField = {
  name: 'framing',
  type: 'select',
  label: 'Framing',
  required: false,
  defaultValue: 'center_crop',
  options: [
    { value: 'center_crop', label: 'Center crop' },
    { value: 'letterbox', label: 'Letterbox' },
  ],
};

function launch() {
  fireEvent.click(screen.getByRole('button', { name: /launch/i }));
}

describe('TriggerForm multiselect', () => {
  it('pre-fills from the wire `default` key the declaration uses', () => {
    const wire = { ...RATIOS, defaultValue: undefined, default: ['1x1'] };
    render(<TriggerForm fields={[wire]} onSubmit={vi.fn()} />);
    expect(screen.getByRole('checkbox', { name: /1:1/ })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: /9:16/ })).not.toBeChecked();
  });

  it('renders one checkbox per option with the default checked', () => {
    render(<TriggerForm fields={[RATIOS]} onSubmit={vi.fn()} />);
    expect(screen.getByRole('group', { name: 'Aspect ratios' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '9:16 vertical' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: '1:1 square' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: '16:9 landscape' })).not.toBeChecked();
  });

  it('submits the selected values as a string array, in option order', () => {
    const onSubmit = vi.fn();
    render(<TriggerForm fields={[RATIOS, FRAMING]} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole('checkbox', { name: '16:9 landscape' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '1:1 square' }));
    launch();
    expect(onSubmit).toHaveBeenCalledWith({
      aspect_ratios: ['9x16', '16x9', '1x1'],
      framing: 'center_crop',
    });
  });

  it('treats an emptied required multiselect as missing', () => {
    const onSubmit = vi.fn();
    render(<TriggerForm fields={[RATIOS]} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole('checkbox', { name: '9:16 vertical' }));
    launch();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it('omits an empty optional multiselect from the payload', () => {
    const onSubmit = vi.fn();
    render(
      <TriggerForm
        fields={[{ ...RATIOS, required: false, defaultValue: undefined }]}
        onSubmit={onSubmit}
      />
    );
    launch();
    expect(onSubmit).toHaveBeenCalledWith({});
  });
});
