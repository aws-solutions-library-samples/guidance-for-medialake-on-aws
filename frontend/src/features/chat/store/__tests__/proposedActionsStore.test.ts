/**
 * Proposed actions outliving the conversation that made them.
 *
 * The bug: an action card lived only as a `ui_action` data part on the assistant
 * message that produced it. The next run emits a MESSAGES_SNAPSHOT, the AG-UI
 * runtime imports it over the thread, and the snapshot — built from the model's
 * messages — has no data parts. So the card was replaced out of existence while
 * still unapplied, taking the Apply button with it. Reproduced live: the card
 * vanished within 4 seconds of sending a follow-up message.
 *
 * These pin the two properties that fix asks for: the proposal survives whatever
 * follows it, and applying it once cannot be repeated.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { useProposedActionsStore } from '../proposedActionsStore';

const reset = () => useProposedActionsStore.setState({ bySession: {} });
const store = () => useProposedActionsStore.getState();
const proposalsIn = (sessionId: string) => store().bySession[sessionId] ?? [];

const NAVIGATE = {
  actionId: 'act_0_1',
  actionType: 'navigate',
  payload: { target_path: '/assets' },
  summary: 'Go to assets',
};

describe('recording a proposal', () => {
  beforeEach(reset);

  it('keeps it against its own session', () => {
    store().actions.record('s1', NAVIGATE);
    expect(proposalsIn('s1')).toHaveLength(1);
    expect(proposalsIn('s1')[0]).toMatchObject({ actionType: 'navigate', outcome: 'pending' });
  });

  it('does not leak a proposal into another session', () => {
    // A proposal belongs to the conversation that made it.
    store().actions.record('s1', NAVIGATE);
    expect(proposalsIn('s2')).toHaveLength(0);
  });

  it('is idempotent, because the data part re-renders on every new message', () => {
    store().actions.record('s1', NAVIGATE);
    store().actions.record('s1', NAVIGATE);
    store().actions.record('s1', NAVIGATE);
    expect(proposalsIn('s1')).toHaveLength(1);
  });

  it('does not resurrect an applied proposal as pending', () => {
    // The re-record path is what would otherwise re-arm an already-used Apply.
    store().actions.record('s1', NAVIGATE);
    store().actions.markApplied('s1', NAVIGATE.actionId);
    store().actions.record('s1', NAVIGATE);
    expect(proposalsIn('s1')[0].outcome).toBe('applied');
  });

  it('keeps several proposals in the order they were made', () => {
    store().actions.record('s1', NAVIGATE);
    store().actions.record('s1', { ...NAVIGATE, actionId: 'act_1_2', actionType: 'open_drawer' });
    expect(proposalsIn('s1').map((p) => p.actionType)).toEqual(['navigate', 'open_drawer']);
  });
});

describe('applying a proposal', () => {
  beforeEach(reset);

  it('marks it applied and KEEPS it', () => {
    // The card is the record of what was proposed; removing it on success reads as
    // the action having been lost.
    store().actions.record('s1', NAVIGATE);
    store().actions.markApplied('s1', NAVIGATE.actionId);
    expect(proposalsIn('s1')).toHaveLength(1);
    expect(proposalsIn('s1')[0].outcome).toBe('applied');
  });

  it('leaves other proposals pending', () => {
    store().actions.record('s1', NAVIGATE);
    store().actions.record('s1', { ...NAVIGATE, actionId: 'act_1_2' });
    store().actions.markApplied('s1', NAVIGATE.actionId);
    expect(proposalsIn('s1').map((p) => p.outcome)).toEqual(['applied', 'pending']);
  });

  it('ignores an unknown session or action', () => {
    expect(() => store().actions.markApplied('nope', 'nope')).not.toThrow();
    store().actions.record('s1', NAVIGATE);
    store().actions.markApplied('s1', 'not-an-action');
    expect(proposalsIn('s1')[0].outcome).toBe('pending');
  });
});

describe('removing proposals', () => {
  beforeEach(reset);

  it('dismisses one', () => {
    store().actions.record('s1', NAVIGATE);
    store().actions.dismiss('s1', NAVIGATE.actionId);
    expect(proposalsIn('s1')).toHaveLength(0);
  });

  it('clears a whole session', () => {
    store().actions.record('s1', NAVIGATE);
    store().actions.record('s2', NAVIGATE);
    store().actions.clearSession('s1');
    expect(proposalsIn('s1')).toHaveLength(0);
    expect(proposalsIn('s2')).toHaveLength(1);
  });
});
