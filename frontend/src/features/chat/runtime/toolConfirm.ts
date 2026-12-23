/**
 * Asking the user before a browser-run tool does something that matters.
 *
 * Server tools pause on the server (approval-gated tools). A frontend tool runs in the
 * browser, so its approval happens here: the handler calls `confirmToolAction`, the chat
 * shows a card on that tool call with the real details, and the handler continues only
 * when the user approves. Declining answers the model `{ declined: true }`, so it can say
 * so rather than retry.
 *
 * "Don't ask again in this chat" is offered for repeatable, reversible kinds (saving a
 * draft). Deploying and running always ask: they create infrastructure or start work.
 */
import { create } from 'zustand';

export interface ConfirmRequest {
  /** The tool call the card belongs to. */
  toolCallId: string;
  /** What kind of action, for "don't ask again" and the card's wording. */
  kind: 'save' | 'deploy' | 'run';
  title: string;
  /** One line per fact the user should see before deciding. */
  details: string[];
  approveLabel: string;
  /** Offer "don't ask again in this chat" (reversible actions only). */
  allowRemember?: boolean;
}

interface Pending extends ConfirmRequest {
  resolve: (approved: boolean) => void;
}

interface ConfirmState {
  pending: Record<string, Pending>;
  /** `${sessionKey}:${kind}` the user said not to ask about again. */
  remembered: Set<string>;
  sessionKey: string;
}

const useConfirmStore = create<ConfirmState>(() => ({
  pending: {},
  remembered: new Set(),
  sessionKey: 'default',
}));

/** Which chat "don't ask again" applies to: set by the chat panel per session. */
export function setConfirmSession(sessionKey: string | null): void {
  useConfirmStore.setState({ sessionKey: sessionKey ?? 'default' });
}

/**
 * Ask, and wait. Resolves `true` when the user approves (or said not to ask again for this
 * kind in this chat), `false` when they decline.
 */
export function confirmToolAction(request: ConfirmRequest): Promise<boolean> {
  const { remembered, sessionKey } = useConfirmStore.getState();
  if (request.allowRemember && remembered.has(`${sessionKey}:${request.kind}`)) {
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    useConfirmStore.setState((s) => ({
      pending: { ...s.pending, [request.toolCallId]: { ...request, resolve } },
    }));
  });
}

/** Answer a pending card. */
export function answerToolAction(toolCallId: string, approved: boolean, remember = false): void {
  const state = useConfirmStore.getState();
  const entry = state.pending[toolCallId];
  if (!entry) return;
  const pending = { ...state.pending };
  delete pending[toolCallId];
  const remembered = new Set(state.remembered);
  if (approved && remember && entry.allowRemember) {
    remembered.add(`${state.sessionKey}:${entry.kind}`);
  }
  useConfirmStore.setState({ pending, remembered });
  entry.resolve(approved);
}

/**
 * Decline every card still waiting: the user sent a new message instead of answering.
 * The tools answer `declined`, the turn ends, and the new message runs next.
 */
export function declinePendingToolActions(): void {
  for (const id of Object.keys(useConfirmStore.getState().pending)) answerToolAction(id, false);
}

/** The pending card for a tool call, if any. */
export const usePendingConfirm = (toolCallId: string | undefined) =>
  useConfirmStore((s) => (toolCallId ? s.pending[toolCallId] : undefined));

/** Whether any card is waiting, for the thread's live region. */
export const useAnyPendingConfirm = (): boolean =>
  useConfirmStore((s) => Object.keys(s.pending).length > 0);

/** For tests. */
export function resetToolConfirms(): void {
  useConfirmStore.setState({ pending: {}, remembered: new Set(), sessionKey: 'default' });
}
