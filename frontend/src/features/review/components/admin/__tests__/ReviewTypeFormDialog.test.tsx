/**
 * ReviewTypeFormDialog tests.
 *
 * Covers: required-field validation blocks submit; built-in (isSystem) types
 * are deactivate-only (fields locked, only the active toggle submits).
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
  useCreateReviewType: () => ({ mutate: createMutate, isPending: false }),
  useUpdateReviewType: () => ({ mutate: updateMutate, isPending: false }),
  useReviewQueues: () => ({ data: [{ queueId: 'identity', name: 'Identity' }] }),
}));

import { ReviewTypeFormDialog } from '../ReviewTypeFormDialog';
import type { ReviewType } from '../../../types/review';

function makeType(overrides: Partial<ReviewType> = {}): ReviewType {
  return {
    typeId: 'general',
    tenantId: 't-1',
    name: 'General',
    description: '',
    defaultSlaHours: 24,
    defaultPriority: 'normal',
    allowedDecisions: ['approve', 'reject', 'request_changes'],
    requiresChecklist: false,
    checklistItems: [],
    maxRevisionCycles: 10,
    isSystem: false,
    isActive: true,
    createdAt: '2026-06-01',
    updatedAt: '2026-06-01',
    ...overrides,
  };
}

beforeEach(() => {
  createMutate.mockReset();
  updateMutate.mockReset();
});
afterEach(() => cleanup());

describe('ReviewTypeFormDialog', () => {
  it('blocks create submit when the name is empty (validation)', async () => {
    render(<ReviewTypeFormDialog isOpen onClose={vi.fn()} reviewType={null} />);
    // Name starts empty → Save should not call the create mutation.
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(createMutate).not.toHaveBeenCalled();
    expect(screen.getByText('common:VALIDATION.REQUIRED')).toBeInTheDocument();
  });

  it('creates with a valid payload', async () => {
    render(<ReviewTypeFormDialog isOpen onClose={vi.fn()} reviewType={null} />);
    await userEvent.type(
      screen.getByRole('textbox', { name: 'ADMIN.TYPES.FORM.NAME' }),
      'Editorial'
    );
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(createMutate).toHaveBeenCalledTimes(1);
    const payload = createMutate.mock.calls[0][0];
    expect(payload.name).toBe('Editorial');
    expect(payload.allowedDecisions.length).toBeGreaterThan(0);
  });

  it('locks fields and shows the deactivate-only notice for built-in types', () => {
    render(
      <ReviewTypeFormDialog isOpen onClose={vi.fn()} reviewType={makeType({ isSystem: true })} />
    );
    expect(screen.getByTestId('system-type-notice')).toBeInTheDocument();
    // The name field is disabled for a built-in type.
    const nameField = screen.getByRole('textbox', { name: 'ADMIN.TYPES.FORM.NAME' });
    expect(nameField).toBeDisabled();
  });

  it('submits only the active flag for a built-in type (deactivate-only)', async () => {
    render(
      <ReviewTypeFormDialog
        isOpen
        onClose={vi.fn()}
        reviewType={makeType({ isSystem: true, isActive: true })}
      />
    );
    // Toggle active off, then save — should call update, not create.
    const switches = screen.getAllByRole('switch');
    await userEvent.click(switches[switches.length - 1]);
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(updateMutate).toHaveBeenCalledTimes(1);
    const [{ typeId, data }] = updateMutate.mock.calls[0];
    expect(typeId).toBe('general');
    expect(data.isActive).toBe(false);
  });
});
