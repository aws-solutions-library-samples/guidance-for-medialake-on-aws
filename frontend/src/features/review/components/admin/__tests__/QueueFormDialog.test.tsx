/**
 * QueueFormDialog tests — lease and grace bounds, version-guarded edits.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

const createMutate = vi.fn();
const updateMutate = vi.fn();

vi.mock('../../../api', () => ({
  useCreateReviewQueue: () => ({ mutate: createMutate, isPending: false }),
  useUpdateReviewQueue: () => ({ mutate: updateMutate, isPending: false }),
}));

import { QueueFormDialog } from '../QueueFormDialog';
import { validateQueueForm } from '../../../utils/queues';

beforeEach(() => {
  createMutate.mockReset();
  updateMutate.mockReset();
});
afterEach(() => cleanup());

const field = (name: string) => screen.getByRole('textbox', { name }) as HTMLInputElement;
const number = (name: string) => screen.getByRole('spinbutton', { name }) as HTMLInputElement;

describe('validateQueueForm', () => {
  const form = { name: 'QC', description: '', lease: '30', grace: '' };
  it('accepts the defaults and leaves an empty grace to the review type', () => {
    expect(validateQueueForm(form, 'r', 'l', 'g').input).toEqual({
      name: 'QC',
      description: '',
      claimLeaseMinutes: 30,
      overdueGraceHours: null,
    });
  });

  it.each([
    ['4', 'lease'],
    ['481', 'lease'],
    ['7.5', 'lease'],
  ])('refuses a lease of %s minutes', (lease, key) => {
    const { input, errors } = validateQueueForm({ ...form, lease }, 'r', 'l', 'g');
    expect(input).toBeUndefined();
    expect(errors).toHaveProperty(key, 'l');
  });

  it.each(['-1', '721'])('refuses a grace of %s hours', (grace) => {
    expect(validateQueueForm({ ...form, grace }, 'r', 'l', 'g').errors.grace).toBe('g');
  });
});

describe('QueueFormDialog', () => {
  it('creates a queue with its lease and grace', async () => {
    render(<QueueFormDialog isOpen onClose={vi.fn()} queue={null} />);
    await userEvent.type(field('ADMIN.QUEUES.FORM.NAME'), 'Legal');
    await userEvent.clear(number('ADMIN.QUEUES.FORM.LEASE'));
    await userEvent.type(number('ADMIN.QUEUES.FORM.LEASE'), '60');
    await userEvent.type(number('ADMIN.QUEUES.FORM.GRACE'), '4');
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(createMutate).toHaveBeenCalledTimes(1);
    expect(createMutate.mock.calls[0][0]).toMatchObject({
      name: 'Legal',
      claimLeaseMinutes: 60,
      overdueGraceHours: 4,
    });
  });

  it('sends the version it read when editing, and keeps a system queue’s name', async () => {
    render(
      <QueueFormDialog
        isOpen
        onClose={vi.fn()}
        queue={{
          queueId: 'identity',
          name: 'Identity',
          description: '',
          claimLeaseMinutes: 30,
          isSystem: true,
          version: 3,
        }}
      />
    );
    expect(field('ADMIN.QUEUES.FORM.NAME')).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(updateMutate.mock.calls[0][0]).toMatchObject({
      queueId: 'identity',
      data: { name: 'Identity', expectedVersion: 3 },
    });
  });
});
