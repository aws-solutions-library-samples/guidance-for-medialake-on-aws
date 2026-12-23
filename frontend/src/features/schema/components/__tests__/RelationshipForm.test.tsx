/**
 * The relationship rules form edits exactly the backend contract and shows what publish
 * would refuse.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

import { RelationshipForm } from '../RelationshipForm';
import { EMPTY_RELATIONSHIP } from '../draft-content';
import { relationshipProblems } from '../relationship-rules';
import type { RelationshipSpec } from '../../types';

function Harness({
  onChange,
  disabled,
}: {
  onChange: (v: RelationshipSpec) => void;
  disabled?: boolean;
}) {
  const [value, setValue] = useState<RelationshipSpec>(EMPTY_RELATIONSHIP);
  return (
    <RelationshipForm
      value={value}
      isDisabled={disabled}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
    />
  );
}

describe('RelationshipForm', () => {
  it('edits endpoints, reverse label and a pairing', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    await userEvent.type(
      screen.getByRole('textbox', { name: 'RELATIONSHIP.SOURCE_TYPES' }),
      'person'
    );
    await userEvent.type(
      screen.getByRole('textbox', { name: 'RELATIONSHIP.TARGET_TYPES' }),
      'organization'
    );
    await userEvent.type(
      screen.getByRole('textbox', { name: 'RELATIONSHIP.REVERSE_LABEL' }),
      'employs'
    );
    await userEvent.click(screen.getByText('RELATIONSHIP.ADD_PAIR'));
    const last = onChange.mock.calls[onChange.mock.calls.length - 1][0] as RelationshipSpec;
    expect(last).toMatchObject({
      sourceTypes: ['person'],
      targetTypes: ['organization'],
      reverseLabel: 'employs',
      cardinality: 'many_to_many',
      endpointPairs: [{ source: 'person', target: 'organization', edgeValues: {} }],
    });
    expect(screen.queryByLabelText('RELATIONSHIP.PROBLEMS')).not.toBeInTheDocument();
  });

  it('lists what publish would refuse on an empty contract', () => {
    render(<Harness onChange={vi.fn()} />);
    expect(screen.getByText('RELATIONSHIP.PROBLEM_NO_SOURCE {"values":""}')).toBeInTheDocument();
    expect(
      screen.getByText('RELATIONSHIP.PROBLEM_NO_REVERSE_LABEL {"values":""}')
    ).toBeInTheDocument();
  });

  it('is read-only when the caller may not edit', () => {
    render(<Harness onChange={vi.fn()} disabled />);
    expect(screen.getByRole('textbox', { name: 'RELATIONSHIP.SOURCE_TYPES' })).toBeDisabled();
    expect(screen.queryByText('RELATIONSHIP.ADD_PAIR')).not.toBeInTheDocument();
  });

  it('flags an unpaired type and a pairing outside the lists', () => {
    const problems = relationshipProblems({
      ...EMPTY_RELATIONSHIP,
      sourceTypes: ['person', 'character'],
      targetTypes: ['work'],
      reverseLabel: 'x',
      endpointPairs: [
        { source: 'person', target: 'work', edgeValues: {} },
        { source: 'place', target: 'work', edgeValues: {} },
      ],
    });
    expect(problems.map((p) => p.key)).toEqual(['PAIR_OUTSIDE_TYPES', 'UNPAIRED_SOURCE']);
  });
});
