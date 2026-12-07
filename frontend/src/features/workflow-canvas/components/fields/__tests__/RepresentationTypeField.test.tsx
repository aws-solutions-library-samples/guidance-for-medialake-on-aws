import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { RepresentationTypeField } from '../RepresentationTypeField';

const baseProps = {
  label: 'Representation type(s)',
  error: undefined,
  showError: false,
  t: (k: string) => k, // identity translator for assertions on keys
};

describe('RepresentationTypeField', () => {
  it('does not warn in promote mode when no derive-only type is selected', () => {
    render(
      <RepresentationTypeField
        {...baseProps}
        value={['proxy/viewing']}
        allValues={{ mode: 'promote' }}
        onChange={() => {}}
        onSetField={() => {}}
      />
    );
    expect(screen.queryByText('NODES.REPRESENTATION_REGISTER.SWITCH_TO_DERIVE')).toBeNull();
  });

  it('warns + offers Switch to Derive in promote mode when master is selected', () => {
    render(
      <RepresentationTypeField
        {...baseProps}
        value={['master/preservation']}
        allValues={{ mode: 'promote' }}
        onChange={() => {}}
        onSetField={() => {}}
      />
    );
    expect(
      screen.getByText('NODES.REPRESENTATION_REGISTER.MASTER_MEZZANINE_WARNING')
    ).toBeInTheDocument();
  });

  it('Switch to Derive sets mode=derive via onSetField', () => {
    const onSetField = vi.fn();
    render(
      <RepresentationTypeField
        {...baseProps}
        value={['master/mezzanine']}
        allValues={{ mode: 'promote' }}
        onChange={() => {}}
        onSetField={onSetField}
      />
    );
    fireEvent.click(screen.getByText('NODES.REPRESENTATION_REGISTER.SWITCH_TO_DERIVE'));
    expect(onSetField).toHaveBeenCalledWith('mode', 'derive');
  });

  it('does not warn in derive mode even with master selected', () => {
    render(
      <RepresentationTypeField
        {...baseProps}
        value={['master/preservation']}
        allValues={{ mode: 'derive' }}
        onChange={() => {}}
        onSetField={() => {}}
      />
    );
    expect(screen.queryByText('NODES.REPRESENTATION_REGISTER.SWITCH_TO_DERIVE')).toBeNull();
  });

  it('adds a custom type via the free-text input on Enter', () => {
    const onChange = vi.fn();
    render(
      <RepresentationTypeField
        {...baseProps}
        value={['proxy/viewing']}
        allValues={{ mode: 'promote' }}
        onChange={onChange}
        onSetField={() => {}}
      />
    );
    const input = screen.getByPlaceholderText(
      'NODES.REPRESENTATION_REGISTER.ADD_CUSTOM'
    ) as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'storyboard' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(['proxy/viewing', 'storyboard']);
  });
});
