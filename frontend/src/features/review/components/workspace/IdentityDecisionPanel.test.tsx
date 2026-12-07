/**
 * Tests for IdentityDecisionPanel — the structured identity decision form.
 *
 * What matters here is the shape of what reaches the API, because the API refuses a misplaced
 * or missing field and the reviewer would otherwise see a submit button that appears to do
 * nothing:
 *
 * * **The verb and the identity decision travel together.** Queues, SLA and history are built
 *   on the generic verb; the identity decision says what was decided about the person.
 * * **A deferral is not a terminal verb.** Mapping it to `approve` would close a review nobody
 *   has answered.
 * * **Fields from another kind are pruned.** A reviewer who tried naming and then switched to
 *   merge must not send a `target` the API rejects for a reason the form never showed them.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockMutate = vi.fn();
const mockToastError = vi.fn();
const mockToastSuccess = vi.fn();

vi.mock('../../api', () => ({
  useSubmitDecision: () => ({ mutate: mockMutate, isPending: false }),
  newIdempotencyKey: () => 'idem-key-1',
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Tooltip: ({ children }: any) => <>{children}</>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Focusable: ({ children }: any) => <>{children}</>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button disabled={isDisabled} onClick={onPress}>
      {children}
    </button>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Input: ({ label, value, onChange, isDisabled }: any) => (
    <label>
      {label}
      <input
        aria-label={label}
        value={value ?? ''}
        disabled={isDisabled}
        onChange={(event) => onChange?.(event.target.value)}
      />
    </label>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  TextArea: ({ label, value, onChange, autoFocus }: any) => (
    <label>
      {label}
      <textarea
        aria-label={label}
        value={value ?? ''}
        autoFocus={autoFocus}
        onChange={(event) => onChange?.(event.target.value)}
      />
    </label>
  ),
  // The real RAC Select is a listbox popover; a button per option keeps the assertions about
  // the decision shape rather than about popover mechanics.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Select: ({ label, items, onSelectionChange, children }: any) => (
    <div>
      <span>{label}</span>
      {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
      {(items ?? []).map((item: any) => (
        <button key={item.id} onClick={() => onSelectionChange?.(item.id)}>
          {`${label}:${item.id}`}
        </button>
      ))}
      {/* Exercise the render prop so a signature change is caught here too. */}
      <div hidden>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
        {(items ?? []).map((item: any) => (
          <span key={item.id}>{children?.(item)}</span>
        ))}
      </div>
    </div>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  SelectItem: ({ children }: any) => <span>{children}</span>,
  toast: { error: (m: string) => mockToastError(m), success: (m: string) => mockToastSuccess(m) },
}));

import { IdentityDecisionPanel } from './IdentityDecisionPanel';
import type { Review } from '../../types/review';

function review(purpose: Review['purpose'] = 'identity.naming'): Review {
  return { reviewId: 'rev-1', purpose } as unknown as Review;
}

/** A naming review carrying ranked matches, which is what `accept-suggestion` acts on. */
function reviewWithMatches(
  matches: Array<{ entityId: string; similarity: number; suppressed?: boolean }>
): Review {
  return {
    reviewId: 'rev-1',
    purpose: 'identity.naming',
    identityNaming: { candidate: { clusterId: 'c-1' }, occurrences: [], rankedMatches: matches },
  } as unknown as Review;
}

const submitted = () => mockMutate.mock.calls[0]?.[0];

beforeEach(() => {
  vi.clearAllMocks();
});

describe('IdentityDecisionPanel', () => {
  it('renders nothing for a generic review', () => {
    // The generic decision panel handles those; two decision surfaces at once would let a
    // reviewer approve an identity review without saying who the person is.
    const { container } = render(<IdentityDecisionPanel review={review('generic')} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('offers naming and keep-distinct on a naming review, and not merge', () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);

    expect(screen.getByText('IDENTITY.DECISION.KIND_LABEL:name')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.DECISION.KIND_LABEL:defer')).toBeInTheDocument();
    expect(screen.queryByText('IDENTITY.DECISION.KIND_LABEL:merge_into')).not.toBeInTheDocument();
  });

  it('offers merge on a merge review, and not naming', () => {
    render(<IdentityDecisionPanel review={review('identity.merge')} />);

    expect(screen.getByText('IDENTITY.DECISION.KIND_LABEL:merge_into')).toBeInTheDocument();
    expect(screen.queryByText('IDENTITY.DECISION.KIND_LABEL:name')).not.toBeInTheDocument();
  });

  it('blocks submission until the decision is complete, and says why', () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);

    // A disabled button with a reason beats a 400 the reviewer has to interpret.
    expect(screen.getByTestId('identity-decision-blocker')).toHaveTextContent(
      'IDENTITY.DECISION.ERROR_TARGET_MISSING'
    );
    expect(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' })).toBeDisabled();
  });

  it('submits a name decision for an existing identity with the approve verb', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    expect(submitted().input.decision).toBe('approve');
    expect(submitted().input.identityDecision).toEqual({
      kind: 'name',
      target: { entityId: 'e-1' },
    });
  });

  it('submits a name decision for a new identity carrying its kind', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.NEW_NAME_LABEL'), 'Jane Doe');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    // `identityKind` cannot be inferred from a name, and it is what distinguishes a real
    // person from a character they portray.
    expect(submitted().input.identityDecision.target).toEqual({
      name: 'Jane Doe',
      identityKind: 'human_person',
    });
  });

  it('disables the new-identity fields once an existing id is supplied', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');

    // Exactly one of the two. Letting both be filled is what the API refuses.
    expect(screen.getByLabelText('IDENTITY.DECISION.NEW_NAME_LABEL')).toBeDisabled();
  });

  it('pre-fills from a match the reviewer picked in the evidence panel', () => {
    render(
      <IdentityDecisionPanel review={review('identity.naming')} prefilledEntityId="e-matched" />
    );

    expect(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL')).toHaveValue('e-matched');
    // Pre-filled, not submitted: a person still confirms it.
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('lets the reviewer CLEAR a prefilled match and name somebody else', async () => {
    // The disagreement path. The prefill used to be OR-ed in at read time, so emptying
    // the field fell straight back to it — and because a present value disables the
    // new-name inputs, "this is not that person" was unreachable.
    render(
      <IdentityDecisionPanel review={review('identity.naming')} prefilledEntityId="e-matched" />
    );

    const existing = screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL');
    await userEvent.clear(existing);

    expect(existing).toHaveValue('');
    expect(screen.getByLabelText('IDENTITY.DECISION.NEW_NAME_LABEL')).toBeEnabled();
  });

  it('submits a deferral with the only non-terminal verb', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:defer'));
    await userEvent.type(
      screen.getByLabelText('IDENTITY.DECISION.DEFER_REASON_LABEL'),
      'Need a clearer frame'
    );
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    // `request_changes` is the only verb that does not finalize. `approve` would close a
    // review nobody has answered.
    expect(submitted().input.decision).toBe('request_changes');
    expect(submitted().input.identityDecision).toEqual({
      kind: 'defer',
      defer: { reason: 'Need a clearer frame' },
    });
  });

  it('submits a keep-distinct decision with the reject verb and no typed-in pair', async () => {
    render(<IdentityDecisionPanel review={review('identity.merge')} />);
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person'));
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    expect(submitted().input.decision).toBe('reject');
    // No negativeConstraint: the server derives the suppressed pair from the two
    // identities the review is comparing. Asking the reviewer to retype what is on
    // screen only gives them a way to get it wrong.
    expect(submitted().input.identityDecision).toEqual({ kind: 'reject_not_person' });
  });

  it('lets a naming review record "not a person" at all', async () => {
    // A poster, a reflection, a face on a screen in shot. There is no second identity to
    // be distinct from — an earlier version of this form demanded one and so made this
    // decision impossible to submit.
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person'));

    expect(screen.queryByTestId('identity-decision-blocker')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));
    expect(submitted().input.identityDecision).toEqual({ kind: 'reject_not_person' });
  });

  it('says which kind of rejection this is, because the outcomes differ', async () => {
    render(<IdentityDecisionPanel review={review('identity.merge')} />);
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person'));
    expect(screen.getByText('IDENTITY.DECISION.REJECT_MERGE_HINT')).toBeInTheDocument();

    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.click(screen.getAllByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person')[1]);
    expect(screen.getByText('IDENTITY.DECISION.REJECT_NAMING_HINT')).toBeInTheDocument();
  });

  it('does not offer a scope or expiry for a keep-distinct decision', async () => {
    render(<IdentityDecisionPanel review={review('identity.merge')} />);
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person'));

    // Somebody asked would pick "forever", which keeps blocking correct matches after an
    // appearance changes. The API's default — tenant scope, 180 days — is the policy.
    expect(screen.getByText('IDENTITY.DECISION.CONSTRAINT_HINT')).toBeInTheDocument();
    expect(screen.queryByLabelText(/SCOPE/)).not.toBeInTheDocument();
  });

  it('prunes fields belonging to a kind the reviewer moved away from', async () => {
    render(<IdentityDecisionPanel review={review('identity.merge')} />);
    // Visit keep-distinct, then switch to merge, fill it and submit.
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:reject_not_person'));
    await userEvent.click(screen.getByText('IDENTITY.DECISION.KIND_LABEL:merge_into'));
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.MERGE_TARGET_LABEL'), 'e-2');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    // The stray `negativeConstraint` would be refused as misplaced, for a reason the form
    // never showed.
    expect(submitted().input.identityDecision).toEqual({
      kind: 'merge_into',
      mergeTargetEntityId: 'e-2',
    });
  });

  it('sends a fresh idempotency key', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    expect(submitted().idempotencyKey).toBe('idem-key-1');
  });

  it('carries the rationale as both notes and part of the decision', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');
    await userEvent.type(
      screen.getByLabelText('IDENTITY.DECISION.RATIONALE_LABEL'),
      'Matches the archive photo'
    );
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    // The generic notes field is what the review history renders; the decision's own
    // rationale is what the typed callback carries to the pipeline.
    expect(submitted().input.notes).toBe('Matches the archive photo');
    expect(submitted().input.identityDecision.rationale).toBe('Matches the archive photo');
  });

  it('advances after a successful submission', async () => {
    const onDecided = vi.fn();
    mockMutate.mockImplementation((_vars, opts) => opts?.onSuccess?.());

    render(<IdentityDecisionPanel review={review('identity.naming')} onDecided={onDecided} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    // Right for every kind, deferral included: the reviewer is done with THIS review either
    // way.
    expect(onDecided).toHaveBeenCalled();
    expect(mockToastSuccess).toHaveBeenCalledWith('IDENTITY.DECISION.SUBMITTED');
  });

  it('reports a failed submission without advancing', async () => {
    const onDecided = vi.fn();
    mockMutate.mockImplementation((_vars, opts) => opts?.onError?.(new Error('nope')));

    render(<IdentityDecisionPanel review={review('identity.naming')} onDecided={onDecided} />);
    await userEvent.type(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL'), 'e-1');
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' }));

    expect(mockToastError).toHaveBeenCalledWith('IDENTITY.DECISION.FAILED');
    expect(onDecided).not.toHaveBeenCalled();
  });
});

/**
 * Keyboard-first triage.
 *
 * Triage volume is the point, so these are the bindings a reviewer leans on hundreds of times
 * a session. The refusals are the load-bearing part: a layer that fires while somebody is
 * typing a name eats characters, and the bug presents as a broken text field.
 */
describe('IdentityDecisionPanel — keyboard triage', () => {
  it('accepts the best live suggestion into the form on `a`', async () => {
    render(
      <IdentityDecisionPanel
        review={reviewWithMatches([
          { entityId: 'e-weak', similarity: 71 },
          { entityId: 'e-strong', similarity: 96 },
        ])}
      />
    );
    await userEvent.keyboard('a');

    // Best similarity, not first in the array.
    expect(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL')).toHaveValue('e-strong');
    // Filled, never submitted — a single unconfirmed keystroke must not name a person.
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('skips a suppressed match, which somebody already rejected', async () => {
    render(
      <IdentityDecisionPanel
        review={reviewWithMatches([
          { entityId: 'e-suppressed', similarity: 99, suppressed: true },
          { entityId: 'e-live', similarity: 80 },
        ])}
      />
    );
    await userEvent.keyboard('a');

    expect(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL')).toHaveValue('e-live');
  });

  it('does nothing on `a` when there is no suggestion, and does not advertise the key', async () => {
    // A merge review names no survivor. Picking `left` because it is first would decide, on a
    // keystroke, which of two people's records is absorbed into the other.
    render(<IdentityDecisionPanel review={review('identity.merge')} />);
    await userEvent.keyboard('a');

    expect(screen.getByLabelText('IDENTITY.DECISION.MERGE_TARGET_LABEL')).toHaveValue('');
    expect(screen.queryByText('IDENTITY.DECISION.SHORTCUT_ACCEPT')).not.toBeInTheDocument();
  });

  it('switches to a deferral on `d` and puts the cursor in the reason', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.keyboard('d');

    const reason = screen.getByLabelText('IDENTITY.DECISION.DEFER_REASON_LABEL');
    expect(reason).toBeInTheDocument();
    // Otherwise the next thing they type goes nowhere and the shortcut saved nothing.
    expect(reason).toHaveFocus();
  });

  it('skips to the next candidate on `n`', async () => {
    const onNextCandidate = vi.fn();
    render(
      <IdentityDecisionPanel review={review('identity.naming')} onNextCandidate={onNextCandidate} />
    );
    await userEvent.keyboard('n');

    expect(onNextCandidate).toHaveBeenCalledTimes(1);
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('submits a complete decision on `s`', async () => {
    render(
      <IdentityDecisionPanel review={reviewWithMatches([{ entityId: 'e-1', similarity: 90 }])} />
    );
    await userEvent.keyboard('a');
    await userEvent.keyboard('s');

    expect(submitted().input.identityDecision).toEqual({
      kind: 'name',
      target: { entityId: 'e-1' },
    });
  });

  it('ignores `s` while the decision is incomplete, without an error', async () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);
    await userEvent.keyboard('s');

    // The visible blocker already says which field is missing; a toast on a stray key would
    // turn a mistype into an error message.
    expect(mockMutate).not.toHaveBeenCalled();
    expect(mockToastError).not.toHaveBeenCalled();
  });

  it('stands down while the reviewer is typing in a field', async () => {
    render(
      <IdentityDecisionPanel review={reviewWithMatches([{ entityId: 'e-9', similarity: 90 }])} />
    );
    const notes = screen.getByLabelText('IDENTITY.DECISION.RATIONALE_LABEL');
    // Contains `s`, `a` and `d` — every binding.
    await userEvent.type(notes, 'sad');

    expect(notes).toHaveValue('sad');
    expect(mockMutate).not.toHaveBeenCalled();
    expect(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL')).toHaveValue('');
    expect(screen.queryByLabelText('IDENTITY.DECISION.DEFER_REASON_LABEL')).not.toBeInTheDocument();
  });

  it('leaves modified presses alone', async () => {
    render(
      <IdentityDecisionPanel review={reviewWithMatches([{ entityId: 'e-1', similarity: 90 }])} />
    );
    // Cmd+A is select-all; swallowing it would break behaviour nobody opted into.
    await userEvent.keyboard('{Meta>}a{/Meta}');

    expect(screen.getByLabelText('IDENTITY.DECISION.EXISTING_LABEL')).toHaveValue('');
  });

  it('states the available shortcuts', () => {
    render(
      <IdentityDecisionPanel
        review={reviewWithMatches([{ entityId: 'e-1', similarity: 90 }])}
        onNextCandidate={vi.fn()}
      />
    );

    // A keyboard layer nobody can see is a layer nobody uses.
    expect(screen.getByText('IDENTITY.DECISION.SHORTCUTS_TITLE')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.DECISION.SHORTCUT_ACCEPT')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.DECISION.SHORTCUT_NEXT')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.DECISION.SHORTCUT_SUBMIT')).toBeInTheDocument();
  });

  it('omits the skip shortcut when there is no queue to advance', () => {
    render(<IdentityDecisionPanel review={review('identity.naming')} />);

    expect(screen.queryByText('IDENTITY.DECISION.SHORTCUT_NEXT')).not.toBeInTheDocument();
  });
});

describe('IdentityDecisionPanel — caller may not decide', () => {
  const denied = (r: Review): Review =>
    ({
      ...r,
      viewer: {
        decide: { allowed: false, reason: 'identity_permission' },
        annotate: { allowed: true, reason: null },
        skip: { allowed: true, reason: null },
        reassign: { allowed: true, reason: null },
      },
    }) as unknown as Review;

  it('keeps the form but disables submit and states the reason', () => {
    render(<IdentityDecisionPanel review={denied(review('identity.naming'))} />);
    expect(screen.getByRole('button', { name: 'IDENTITY.DECISION.SUBMIT' })).toBeDisabled();
    expect(screen.getByTestId('decide-reason')).toHaveTextContent(
      'WORKSPACE.CAPABILITY.IDENTITY_PERMISSION'
    );
  });

  it('ignores the decide shortcuts', async () => {
    render(
      <IdentityDecisionPanel
        review={denied(reviewWithMatches([{ entityId: 'e-1', similarity: 0.9 }]))}
      />
    );
    await userEvent.keyboard('s');
    expect(mockMutate).not.toHaveBeenCalled();
  });
});
