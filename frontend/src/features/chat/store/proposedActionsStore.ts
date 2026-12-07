/**
 * Proposed actions, kept where a messages snapshot cannot reach them.
 *
 * An action card used to live only as a `ui_action` data part on the assistant
 * message that produced it. That made it vanish as soon as the conversation
 * continued: the next run emits a MESSAGES_SNAPSHOT, the AG-UI runtime imports it
 * with `applyExternalMessages`, and the snapshot is built from the model's messages
 * — which carry the tool CALL but have no concept of a data part. So the card, and
 * the Apply button with it, were replaced out of existence while the action was
 * still unapplied. `skip_messages_snapshot` on the tool protects the card during its
 * own run and does nothing for the next one.
 *
 * Holding the proposals here instead means the card's lifetime is ours to decide: it
 * stays until it is applied or dismissed, however many messages follow.
 *
 * Per session, because a proposal belongs to the conversation that made it and must
 * not appear in another one.
 *
 * In memory only. A reload drops pending proposals, which is the right default —
 * the payload references a canvas and a catalog that may have moved on, and
 * re-asking is cheap and unambiguous.
 */
import { create } from 'zustand';

export type ProposedActionOutcome = 'pending' | 'applied';

export interface ProposedAction {
  /** Stable id minted by the agent; how a repeat proposal is recognised. */
  actionId: string;
  actionType: string;
  payload: Record<string, unknown>;
  summary?: string;
  outcome: ProposedActionOutcome;
  /** When it was proposed, so cards render oldest-first. */
  proposedAt: number;
}

interface ProposedActionsState {
  /** sessionId → proposals, oldest first. */
  bySession: Record<string, ProposedAction[]>;
  actions: {
    /** Record a proposal, or leave an existing one untouched. */
    record: (sessionId: string, action: Omit<ProposedAction, 'outcome' | 'proposedAt'>) => void;
    /** Mark a proposal applied — the card stays, disabled. */
    markApplied: (sessionId: string, actionId: string) => void;
    /** Remove a proposal entirely. */
    dismiss: (sessionId: string, actionId: string) => void;
    /** Drop every proposal for a session (used when it is deleted). */
    clearSession: (sessionId: string) => void;
  };
}

const EMPTY: readonly ProposedAction[] = Object.freeze([]);

export const useProposedActionsStore = create<ProposedActionsState>((set) => ({
  bySession: {},
  actions: {
    record: (sessionId, action) =>
      set((state) => {
        const existing = state.bySession[sessionId] ?? [];
        // Idempotent: the data part re-renders on every message that arrives, and
        // re-recording would reset an already-applied card to pending.
        if (existing.some((a) => a.actionId === action.actionId)) return state;
        return {
          bySession: {
            ...state.bySession,
            [sessionId]: [...existing, { ...action, outcome: 'pending', proposedAt: Date.now() }],
          },
        };
      }),

    markApplied: (sessionId, actionId) =>
      set((state) => {
        const existing = state.bySession[sessionId];
        if (!existing) return state;
        return {
          bySession: {
            ...state.bySession,
            [sessionId]: existing.map((a) =>
              a.actionId === actionId ? { ...a, outcome: 'applied' } : a
            ),
          },
        };
      }),

    dismiss: (sessionId, actionId) =>
      set((state) => {
        const existing = state.bySession[sessionId];
        if (!existing) return state;
        return {
          bySession: {
            ...state.bySession,
            [sessionId]: existing.filter((a) => a.actionId !== actionId),
          },
        };
      }),

    clearSession: (sessionId) =>
      set((state) => {
        if (!(sessionId in state.bySession)) return state;
        const next = { ...state.bySession };
        delete next[sessionId];
        return { bySession: next };
      }),
  },
}));

/** The proposals for one session, oldest first. Stable empty array when none. */
export const useProposedActions = (sessionId: string | null): readonly ProposedAction[] =>
  useProposedActionsStore((state) => (sessionId ? (state.bySession[sessionId] ?? EMPTY) : EMPTY));

export const useProposedActionsActions = () => useProposedActionsStore((state) => state.actions);
