import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

import type { RuleDocument, RuleFieldCatalog } from '../../types';
import { groupViolations } from '../document';
import { RuleFilterBar } from '../RuleFilterBar';

const catalog: RuleFieldCatalog = {
  target: 'asset',
  schemaVersion: 1,
  limits: { maxDepth: 5, maxLeafClauses: 2 },
  fields: [
    { fieldId: 'media_type', type: 'keyword', operators: ['in', 'exists'] },
    { fieldId: 'duration', type: 'float', operators: ['range', 'exists'] },
  ],
};

const initial: RuleDocument = {
  schemaVersion: 1,
  target: 'asset',
  match: { op: 'and', clauses: [] },
};

/** Holds the document the way a parent would, and reports every change. */
function Harness({
  start = initial,
  onChange,
  errors,
}: {
  start?: RuleDocument;
  onChange?: (doc: RuleDocument) => void;
  errors?: Parameters<typeof RuleFilterBar>[0]['errors'];
}) {
  const [doc, setDoc] = useState(start);
  return (
    <RuleFilterBar
      value={doc}
      catalog={catalog}
      errors={errors}
      onChange={(next) => {
        setDoc(next);
        onChange?.(next);
      }}
    />
  );
}

describe('RuleFilterBar', () => {
  it('waits for the field catalog', () => {
    render(<RuleFilterBar value={initial} onChange={vi.fn()} catalog={undefined} />);
    expect(screen.getByTestId('rule-bar-loading')).toBeInTheDocument();
  });

  it('is controlled: it reports a new document and renders only what it is given', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<RuleFilterBar value={initial} onChange={onChange} catalog={catalog} />);

    await user.click(screen.getByTestId('rule-add-condition'));

    expect(onChange).toHaveBeenCalledWith({
      ...initial,
      match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: [] }] },
    });
    // The value did not change, so the bar still shows no condition.
    expect(screen.queryByTestId('rule-condition')).not.toBeInTheDocument();
  });

  it('edits the values of an in condition and summarises it as a removable chip', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Harness onChange={onChange} />);

    await user.click(screen.getByTestId('rule-add-condition'));
    await user.type(screen.getByTestId('rule-leaf-value'), 'video, audio');

    expect(onChange).toHaveBeenLastCalledWith({
      ...initial,
      match: {
        op: 'and',
        clauses: [{ field: 'media_type', op: 'in', value: ['video', 'audio'] }],
      },
    });
    expect(screen.getByTestId('rule-leaf-value')).toHaveValue('video, audio');

    const chipGroup = screen.getByRole('group', { name: 'FILTERS.APPLIED' });
    expect(within(chipGroup).getByText(/RULES\.CHIP\.IN Media type video, audio/)).toBeVisible();

    await user.click(screen.getByRole('button', { name: /FILTERS\.REMOVE_FILTER/ }));
    expect(onChange).toHaveBeenLastCalledWith(initial);
  });

  it('names a field in words, not by its index path, and shows no chip for an empty condition', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByTestId('rule-add-condition'));
    // The new condition has no value yet: nothing to show as an applied filter.
    expect(screen.queryByRole('group', { name: 'FILTERS.APPLIED' })).toBeNull();
    expect(screen.queryByText(/RULES\.CHIP\.IN/)).toBeNull();
    await user.type(screen.getByTestId('rule-leaf-value'), 'x');
    expect(screen.getByText(/RULES\.CHIP\.IN Media type x/)).toBeVisible();
    expect(screen.queryByText(/media_type/)).toBeNull();
  });

  it('excludes a condition by wrapping it in not, and removes it', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <Harness
        onChange={onChange}
        start={{
          ...initial,
          match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video'] }] },
        }}
      />
    );

    await user.click(screen.getByRole('switch', { name: 'RULES.EXCLUDE' }));
    expect(onChange).toHaveBeenLastCalledWith({
      ...initial,
      match: {
        op: 'and',
        clauses: [{ op: 'not', clause: { field: 'media_type', op: 'in', value: ['video'] } }],
      },
    });
    expect(screen.getByRole('switch', { name: 'RULES.EXCLUDE' })).toBeChecked();

    await user.click(screen.getByTestId('rule-leaf-remove'));
    expect(onChange).toHaveBeenLastCalledWith(initial);
    expect(screen.queryByTestId('rule-condition')).not.toBeInTheDocument();
  });

  it('edits a range condition with typed bounds', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <Harness
        onChange={onChange}
        start={{
          ...initial,
          match: { op: 'and', clauses: [{ field: 'duration', op: 'range' }] },
        }}
      />
    );
    await user.type(screen.getByTestId('rule-range-from'), '10');
    await user.type(screen.getByTestId('rule-range-to'), '60');
    expect(onChange).toHaveBeenLastCalledWith({
      ...initial,
      match: { op: 'and', clauses: [{ field: 'duration', op: 'range', gte: 10, lte: 60 }] },
    });
  });

  it('nests a group and stops adding at the catalog limit', async () => {
    const user = userEvent.setup();
    render(<Harness />);

    await user.click(screen.getByTestId('rule-add-group'));
    expect(screen.getAllByTestId('rule-group')).toHaveLength(1);

    // One condition already sits in the group; the limit is two.
    await user.click(screen.getAllByTestId('rule-add-condition')[0]);
    const adds = screen.getAllByTestId('rule-add-condition');
    for (const add of adds) expect(add).toBeDisabled();
    expect(screen.getAllByText(/RULES\.LIMITS/).length).toBeGreaterThan(0);
  });

  it('shows the messages Search sent for a path under the condition they name', () => {
    const errors = groupViolations([
      { path: 'match.clauses[0].field', message: 'UNKNOWN_FIELD: no such field' },
      { path: 'rule.target', message: 'target is wrong' },
    ]);
    render(
      <Harness
        errors={errors}
        start={{
          ...initial,
          match: { op: 'and', clauses: [{ field: 'gone', op: 'exists' }] },
        }}
      />
    );
    const condition = screen.getByTestId('rule-condition');
    expect(within(condition).getByRole('alert')).toHaveTextContent('UNKNOWN_FIELD: no such field');
    expect(screen.getByText('target is wrong')).toBeInTheDocument();
  });

  it('keeps the messages of a not-wrapped condition on that condition', () => {
    const errors = groupViolations([
      { path: 'match.clauses[0].clause.value', message: 'must be a non-empty array' },
    ]);
    render(
      <Harness
        errors={errors}
        start={{
          ...initial,
          match: {
            op: 'and',
            clauses: [{ op: 'not', clause: { field: 'media_type', op: 'in', value: [] } }],
          },
        }}
      />
    );
    expect(within(screen.getByTestId('rule-condition')).getByRole('alert')).toHaveTextContent(
      'must be a non-empty array'
    );
  });
});
