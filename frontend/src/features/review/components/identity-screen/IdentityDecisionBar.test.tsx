/**
 * Tests for IdentityDecisionBar — the horizontal decision bar of the identity screen.
 *
 * Only the item's `allowedDecisions` are offered, a key picks a decision but never sends
 * it, a decision that needs one more answer cannot be sent without it, and a closed
 * question offers nothing.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { IdentityProposalPayload, Review } from '../../types/review';

const mockMutate = vi.fn();

vi.mock('../../api', () => ({
  useDecideIdentityProposal: () => ({ mutate: mockMutate, isPending: false }),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
}));

vi.mock('@/features/entities/api', () => ({
  useEntity: () => ({ data: undefined }),
  useEntities: () => ({ data: [{ id: 'ent-9', name: 'Example Person' }] }),
}));

vi.mock('@/hooks/useDebouncedValue', () => ({
  useDebouncedValue: <T,>(value: T) => value,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled, type, ...rest }: any) => (
    <button
      type={type ?? 'button'}
      disabled={isDisabled}
      onClick={onPress}
      aria-label={rest['aria-label']}
      aria-pressed={rest['aria-pressed']}
    >
      {children}
    </button>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Input: ({ label, value, onChange }: any) => (
    <label>
      {label}
      <input value={value} onChange={(e) => onChange(e.target.value)} />
    </label>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ComboBox: ({ label, items, onSelectionChange }: any) => (
    <label>
      {label}
      <select onChange={(e) => onSelectionChange(e.target.value)}>
        <option value="">-</option>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
        {items.map((item: any) => (
          <option key={item.id} value={item.id}>
            {item.name}
          </option>
        ))}
      </select>
    </label>
  ),
  ComboBoxItem: () => null,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Badge: ({ children }: any) => <span>{children}</span>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Kbd: ({ children }: any) => <kbd>{children}</kbd>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Surface: ({ children, ...rest }: any) => <div aria-label={rest['aria-label']}>{children}</div>,
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { IdentityDecisionBar } from './IdentityDecisionBar';

const sameVoice: IdentityProposalPayload = {
  proposalId: 'vp_1',
  proposalKind: 'voice.same_voice',
  subjects: [
    { role: 'a', clusterId: 'vs_1' },
    { role: 'b', clusterId: 'vs_2' },
  ],
  evidence: [],
  allowedDecisions: ['merge', 'keep_distinct', 'dismiss'],
};

const nameVariant: IdentityProposalPayload = {
  proposalId: 'np_1',
  proposalKind: 'name.variant',
  subjects: [
    { role: 'a', entityId: 'ent-1', name: 'Example Person' },
    { role: 'b', entityId: 'ent-2', name: 'E. Person' },
  ],
  evidence: [],
  allowedDecisions: ['merge', 'keep_distinct'],
};

const faceMatch: IdentityProposalPayload = {
  proposalId: 'fp_1',
  proposalKind: 'face.match',
  subjects: [{ role: 'cluster', clusterId: 'fc_3' }],
  evidence: [],
  allowedDecisions: ['bind_to', 'dismiss'],
};

function renderBar(payload: IdentityProposalPayload, review: Partial<Review> = {}) {
  const props = {
    onDecided: vi.fn(),
    onPrevious: vi.fn(),
    onNext: vi.fn(),
  };
  render(
    <IdentityDecisionBar
      review={{ reviewId: 'r-1', status: 'pending', ...review } as Review}
      payload={payload}
      hasPrevious
      hasNext
      {...props}
    />
  );
  return props;
}

const decisionButton = (verb: string) =>
  screen.getByRole('button', { name: new RegExp(`IDENTITY_QUEUE\\.DECISION\\.${verb}`) });

describe('IdentityDecisionBar', () => {
  beforeEach(() => {
    mockMutate.mockReset();
  });

  it('offers exactly the decisions the item allows', () => {
    renderBar(sameVoice);
    expect(decisionButton('MERGE')).toBeInTheDocument();
    expect(decisionButton('KEEP_DISTINCT')).toBeInTheDocument();
    expect(decisionButton('DISMISS')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /DECISION\.BIND_TO/ })).not.toBeInTheDocument();
  });

  it('picks a decision on its key without sending it', () => {
    renderBar(sameVoice);
    fireEvent.keyDown(window, { key: 'm' });
    expect(decisionButton('MERGE')).toHaveAttribute('aria-pressed', 'true');
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('sends the picked decision on submit', async () => {
    renderBar(sameVoice);
    fireEvent.keyDown(window, { key: 'd' });
    await userEvent.click(screen.getByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ }));
    expect(mockMutate).toHaveBeenCalledTimes(1);
    expect(mockMutate.mock.calls[0]?.[0]).toMatchObject({ decision: 'keep_distinct' });
  });

  it('ignores a key the item does not offer, and one pressed with a modifier', () => {
    renderBar(sameVoice);
    fireEvent.keyDown(window, { key: 'b' });
    fireEvent.keyDown(window, { key: 'm', ctrlKey: true });
    expect(
      screen.queryByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ })
    ).not.toBeInTheDocument();
  });

  it('leaves letters typed into a field alone', async () => {
    renderBar(sameVoice);
    await userEvent.click(decisionButton('DISMISS'));
    const reason = screen.getByLabelText('IDENTITY_SCREEN.RATIONALE_LABEL');
    fireEvent.keyDown(reason, { key: 'm' });
    expect(decisionButton('DISMISS')).toHaveAttribute('aria-pressed', 'true');
    expect(decisionButton('MERGE')).toHaveAttribute('aria-pressed', 'false');
  });

  it('puts the decision down on Escape', () => {
    renderBar(sameVoice);
    fireEvent.keyDown(window, { key: 'm' });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(decisionButton('MERGE')).toHaveAttribute('aria-pressed', 'false');
    expect(
      screen.queryByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ })
    ).not.toBeInTheDocument();
  });

  it('forgets the picked person when the decision is put down and picked again', async () => {
    renderBar(nameVariant);
    await userEvent.click(decisionButton('MERGE'));
    await userEvent.click(screen.getByRole('button', { name: 'E. Person' }));
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.keyDown(window, { key: 'm' });
    // The survivor must be chosen again: a put-down decision keeps no answer.
    expect(screen.getByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'E. Person' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
  });

  it('leaves a letter pressed inside an open list alone', () => {
    renderBar(sameVoice);
    // An open dropdown list finds an option by its first letter; that key is its own.
    const list = document.createElement('div');
    list.setAttribute('role', 'listbox');
    const option = document.createElement('div');
    option.setAttribute('role', 'option');
    list.appendChild(option);
    document.body.appendChild(list);
    try {
      fireEvent.keyDown(option, { key: 'm' });
      expect(decisionButton('MERGE')).toHaveAttribute('aria-pressed', 'false');
    } finally {
      list.remove();
    }
  });

  it('will not send a name-variant merge until a survivor is chosen', async () => {
    renderBar(nameVariant);
    await userEvent.click(decisionButton('MERGE'));
    const submit = screen.getByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ });
    expect(submit).toBeDisabled();
    expect(screen.getByText('IDENTITY_QUEUE.ERROR_SURVIVOR')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'E. Person' }));
    expect(submit).toBeEnabled();
    await userEvent.click(submit);
    expect(mockMutate.mock.calls[0]?.[0]).toMatchObject({ decision: 'merge', survivorId: 'ent-2' });
  });

  it('binds a cluster to the person picked from the search', async () => {
    renderBar(faceMatch);
    await userEvent.click(decisionButton('BIND_TO'));
    const submit = screen.getByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ });
    expect(submit).toBeDisabled();

    await userEvent.selectOptions(screen.getByLabelText('IDENTITY_SCREEN.BIND_LABEL'), 'ent-9');
    await userEvent.click(submit);
    expect(mockMutate.mock.calls[0]?.[0]).toMatchObject({
      decision: 'bind_to',
      targetEntityId: 'ent-9',
    });
  });

  it('offers no decision on a closed question', () => {
    renderBar(sameVoice, { status: 'approved' });
    expect(screen.queryByRole('button', { name: /DECISION\.MERGE/ })).not.toBeInTheDocument();
    expect(screen.getByText('STATUS.APPROVED')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'm' });
    expect(
      screen.queryByRole('button', { name: /IDENTITY_QUEUE\.SUBMIT/ })
    ).not.toBeInTheDocument();
  });

  it('moves to the neighbouring questions from its arrows', async () => {
    const props = renderBar(sameVoice);
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY_SCREEN.NEXT' }));
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY_SCREEN.PREVIOUS' }));
    expect(props.onNext).toHaveBeenCalledTimes(1);
    expect(props.onPrevious).toHaveBeenCalledTimes(1);
  });
});
