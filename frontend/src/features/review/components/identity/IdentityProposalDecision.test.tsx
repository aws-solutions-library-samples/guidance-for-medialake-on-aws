/**
 * Tests for IdentityProposalDecision — the identity queue's decision form.
 *
 * Only the item's `allowedDecisions` are offered, a `name.variant` merge cannot be submitted
 * without a survivor, and the mutation receives the decision the API expects.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { IdentityProposalPayload } from '../../types/review';

const mockMutate = vi.fn();

vi.mock('../../api', () => ({
  useDecideIdentityProposal: () => ({ mutate: mockMutate, isPending: false }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button disabled={isDisabled} onClick={onPress}>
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
  Select: ({ label, items, onSelectionChange }: any) => (
    <label>
      {label}
      <select onChange={(e) => onSelectionChange(e.target.value)}>
        <option value="">-</option>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
        {items.map((item: any) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </select>
    </label>
  ),
  SelectItem: () => null,
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { IdentityProposalDecision } from './IdentityProposalDecision';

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
  proposalId: 'e-1~e-2',
  proposalKind: 'name.variant',
  subjects: [
    { role: 'a', entityId: 'e-1', name: 'Jensen Huang' },
    { role: 'b', entityId: 'e-2', name: 'Jensenwan' },
  ],
  evidence: [],
  allowedDecisions: ['merge', 'keep_distinct', 'dismiss'],
};

describe('IdentityProposalDecision', () => {
  beforeEach(() => mockMutate.mockReset());

  it('offers exactly the allowed decisions', () => {
    render(<IdentityProposalDecision reviewId="rev_1" payload={sameVoice} />);
    expect(screen.getByText('IDENTITY_QUEUE.DECISION.MERGE')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY_QUEUE.DECISION.KEEP_DISTINCT')).toBeInTheDocument();
    expect(screen.queryByText('IDENTITY_QUEUE.DECISION.BIND_TO')).not.toBeInTheDocument();
  });

  it('submits a voice merge', async () => {
    render(<IdentityProposalDecision reviewId="rev_1" payload={sameVoice} />);
    await userEvent.click(screen.getByText('IDENTITY_QUEUE.DECISION.MERGE'));
    await userEvent.click(screen.getByText('IDENTITY_QUEUE.SUBMIT'));
    expect(mockMutate).toHaveBeenCalledWith(
      expect.objectContaining({ decision: 'merge' }),
      expect.anything()
    );
  });

  it('needs a survivor before a name-variant merge can be submitted', async () => {
    render(<IdentityProposalDecision reviewId="rev_1" payload={nameVariant} />);
    await userEvent.click(screen.getByText('IDENTITY_QUEUE.DECISION.MERGE'));
    expect(screen.getByText('IDENTITY_QUEUE.SUBMIT')).toBeDisabled();
    await userEvent.selectOptions(screen.getByRole('combobox'), 'e-1');
    await userEvent.click(screen.getByText('IDENTITY_QUEUE.SUBMIT'));
    expect(mockMutate).toHaveBeenCalledWith(
      expect.objectContaining({ decision: 'merge', survivorId: 'e-1' }),
      expect.anything()
    );
  });
});
