/**
 * A block member's vocabulary can be authored when creating a major.
 *
 * The Schema Service applies a member's `tightenings.enum` (and checks at publish that it
 * narrows); this dialog is where a person sets it for an enum field.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const FIELDS = [
  { fieldId: 'fld-enum', displayName: 'Story Type', type: 'enum' },
  { fieldId: 'fld-text', displayName: 'Headline', type: 'string' },
];
vi.mock('../../api', () => ({
  useSchemaFieldsInfinite: () => ({ data: { pages: [{ data: { items: FIELDS } }] } }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  // A plain select, so the test can pick a field without driving a popover.
  return {
    ...actual,
    Select: ({
      items,
      onSelectionChange,
    }: {
      items: Array<{ id: string; label: string }>;
      onSelectionChange: (key: string) => void;
    }) => (
      <select aria-label="add-field" onChange={(e) => onSelectionChange(e.target.value)}>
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

import { CreateMajorDialog } from '../CreateMajorDialog';

describe('CreateMajorDialog vocabulary', () => {
  it('sends an enum member its allowed values as a tightening, and only for enums', async () => {
    const onSubmit = vi.fn();
    render(
      <CreateMajorDialog
        isOpen
        onClose={vi.fn()}
        onSubmit={onSubmit}
        isPending={false}
        nextMajor={2}
      />
    );
    await userEvent.selectOptions(screen.getByLabelText('add-field'), 'fld-enum');
    await userEvent.selectOptions(screen.getByLabelText('add-field'), 'fld-text');

    const inputs = screen.getAllByLabelText('MAJORS.ALLOWED_VALUES');
    expect(inputs).toHaveLength(1); // the string field offers none
    await userEvent.type(inputs[0], 'report, live_shot ,, analysis');
    await userEvent.click(screen.getByText('MAJORS.CREATE_SUBMIT'));

    const [{ fields }] = onSubmit.mock.calls[0];
    expect(fields[0]).toMatchObject({
      name: 'storyType',
      tightenings: { enum: ['report', 'live_shot', 'analysis'] },
    });
    expect(fields[1].tightenings).toBeUndefined();
  });
});
