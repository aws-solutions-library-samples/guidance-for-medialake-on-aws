import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { SchemaForm } from '../SchemaForm';
import type { JsonSchema } from '../model';

const schema: JsonSchema = {
  type: 'object',
  required: ['title'],
  properties: {
    title: { type: 'string', title: 'Title', description: 'The display title' },
    year: { type: 'integer', title: 'Year' },
    published: { type: 'boolean', title: 'Published' },
    kind: { title: 'Kind', enum: ['film', 'series'] },
    tags: { type: 'array', title: 'Tags', items: { type: 'string' } },
    address: {
      type: 'object',
      title: 'Address',
      properties: { city: { type: 'string', title: 'City' } },
    },
    matrix: { type: 'array', title: 'Matrix', items: { type: 'object' } },
  },
};

function Harness({
  initial = {},
  errors,
  spy,
}: {
  initial?: Record<string, unknown>;
  errors?: Record<string, string>;
  spy?: (value: Record<string, unknown>) => void;
}) {
  const [value, setValue] = useState<Record<string, unknown>>(initial);
  return (
    <SchemaForm
      schema={schema}
      value={value}
      errors={errors}
      idPrefix="t"
      onChange={(next) => {
        setValue(next);
        spy?.(next);
      }}
    />
  );
}

describe('SchemaForm', () => {
  it('labels every control, marks required, and ties description and error to the input', () => {
    render(<Harness errors={{ title: 'Enter a title' }} />);
    const input = screen.getByRole('textbox', { name: /Title \*/ });
    expect(input).toHaveAttribute('aria-describedby', expect.stringContaining('t-title-desc'));
    expect(input).toHaveAttribute('aria-describedby', expect.stringContaining('t-title-err'));
    expect(screen.getByRole('alert')).toHaveTextContent('Enter a title');
    expect(screen.getByText('The display title')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Published' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Address' })).toBeInTheDocument();
  });

  it('writes strings, booleans and nested objects, and removes a cleared value', async () => {
    const user = userEvent.setup();
    const spy = vi.fn();
    render(<Harness spy={spy} />);
    await user.type(screen.getByRole('textbox', { name: /Title/ }), 'Hi');
    expect(spy).toHaveBeenLastCalledWith({ title: 'Hi' });
    await user.click(screen.getByRole('checkbox', { name: 'Published' }));
    expect(spy).toHaveBeenLastCalledWith({ title: 'Hi', published: true });
    await user.type(screen.getByRole('textbox', { name: 'City' }), 'Oslo');
    expect(spy).toHaveBeenLastCalledWith({
      title: 'Hi',
      published: true,
      address: { city: 'Oslo' },
    });
    await user.clear(screen.getByRole('textbox', { name: /Title/ }));
    expect(spy).toHaveBeenLastCalledWith({ published: true, address: { city: 'Oslo' } });
  });

  it('adds, edits and removes entries of a primitive array', async () => {
    const user = userEvent.setup();
    const spy = vi.fn();
    render(<Harness initial={{ tags: ['a'] }} spy={spy} />);
    await user.click(screen.getByRole('button', { name: /SCHEMA_FORM.ADD_ITEM/ }));
    expect(spy).toHaveBeenLastCalledWith({ tags: ['a', ''] });
    await user.click(screen.getAllByRole('button', { name: /SCHEMA_FORM.REMOVE_ITEM/ })[0]!);
    expect(spy).toHaveBeenLastCalledWith({ tags: [''] });
  });

  it('reports an enum choice and says so for a node it cannot render', async () => {
    const user = userEvent.setup();
    const spy = vi.fn();
    render(<Harness spy={spy} />);
    await user.click(screen.getByRole('button', { name: /Kind/ }));
    await user.click(await screen.findByRole('option', { name: 'series' }));
    expect(spy).toHaveBeenLastCalledWith({ kind: 'series' });
    expect(screen.getByTestId('schema-field-matrix-unsupported')).toBeInTheDocument();
  });

  it('shows an item error beside the array entry', () => {
    render(<Harness initial={{ tags: ['a'] }} errors={{ 'tags[0]': 'Too short' }} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Too short');
  });
});

describe('SchemaForm const properties', () => {
  it('shows no row for the server-set block stamp', () => {
    const stamped: JsonSchema = {
      type: 'object',
      properties: {
        _block: { const: 'qa.meta@1' },
        season: { type: 'string', title: 'Season' },
      },
    };
    render(<SchemaForm schema={stamped} value={{}} idPrefix="s" onChange={() => {}} />);
    expect(screen.getByRole('textbox', { name: 'Season' })).toBeInTheDocument();
    expect(screen.queryByText(/_block/)).not.toBeInTheDocument();
    expect(screen.queryByText(/SCHEMA_FORM\.UNSUPPORTED/)).not.toBeInTheDocument();
  });
});
