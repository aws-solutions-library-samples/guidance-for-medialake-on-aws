/**
 * AssistantChatView — the message + composer area of the chat.
 *
 * View only. The AG-UI runtime lives at the application shell in
 * ChatRuntimeMount, so an agent run is not tied to this component's mount: the
 * user can close the panel, switch to the sessions list, or navigate to another
 * route without cancelling the run. This component just renders the themed
 * thread from the runtime already in context and registers the `ui_action`
 * data-part renderer bound to the resolved Chat Capability Registry.
 */
import { useEffect, useMemo, useRef } from 'react';
import { X } from 'lucide-react';
import { AssistantThread } from './AssistantThread';
import type { DataMessagePartComponent } from '@assistant-ui/react';
import {
  GenericActionCard,
  type UiActionData,
  type ActionApplyHandler,
} from './AssistantActionRenderers';
import {
  useChatCapabilities,
  type ResolvedChatCapabilities,
  type ResolvedActionCapability,
} from './useChatCapabilities';
import { useChatAgentId, useChatRuntimeStatus } from './ChatAgentContext';
import { useActiveSessionId } from '../store';
import { useProposedActions, useProposedActionsActions } from '../store/proposedActionsStore';
import { useI18n } from '@/i18n';
import { ModelChip } from '../composer/ModelChip';
import { composerBlockedReason } from '../composer/modelLabel';
import { useChatOptions } from '../composer/useChatOptions';
import { ToolsButton } from '../composer/ToolsPicker';
import { PendingPromptSender } from './PendingPromptSender';

interface AssistantChatViewProps {
  /** Applies a proposed UI action (navigate/filter/select/…) with the user's session. */
  onApplyAction: ActionApplyHandler;
  /**
   * `compact` is for Console's 360 to 600 px chat panel (tighter gutters, one column).
   * The host chooses it; the view never reads the window width.
   */
  density?: 'comfortable' | 'compact';
}

export function AssistantChatView({
  onApplyAction,
  density = 'comfortable',
}: AssistantChatViewProps) {
  const agentId = useChatAgentId();
  const { ready, configured } = useChatRuntimeStatus();
  const { t } = useI18n(['chat']);
  const { data: capabilities } = useChatCapabilities(agentId);
  const sessionId = useActiveSessionId();
  const proposals = useProposedActions(sessionId);
  const { record, markApplied, dismiss } = useProposedActionsActions();
  // A chat whose options list no model takes no message.
  const chatOptions = useChatOptions(sessionId);

  // Held in a ref so the data-part renderer's identity does not change with it.
  const recordRef = useRef(record);
  useEffect(() => {
    recordRef.current = record;
  }, [record]);

  // The ui_action renderer is a by-name registration. Capabilities are kept in a
  // ref (written in an effect, never during render) so the renderer identity
  // stays stable while its closure still reads the latest registry.
  const capsRef = useRef<ResolvedChatCapabilities | undefined>(undefined);
  useEffect(() => {
    capsRef.current = capabilities;
  }, [capabilities]);

  // Renderer for `ui_action` data parts. It RECORDS the proposal and renders
  // nothing itself.
  //
  // The card is drawn from the durable store below instead, because a data part
  // cannot survive the conversation continuing: the next run emits a
  // MESSAGES_SNAPSHOT, the runtime imports it over the thread, and the snapshot —
  // built from the model's messages — has no data parts. The card used to disappear
  // mid-proposal, taking an unclicked Apply with it.
  const uiActionRenderer = useMemo<DataMessagePartComponent>(() => {
    const Comp: DataMessagePartComponent = ({ data }) => {
      const action = data as UiActionData;
      const record = recordRef.current;
      useEffect(() => {
        if (!action?.actionType || !action.actionId || !sessionId) return;
        record(sessionId, {
          actionId: action.actionId,
          actionType: action.actionType,
          payload: action.payload ?? {},
          summary: action.summary,
        });
      }, [action, record]);
      return null;
    };
    return Comp;
  }, [sessionId]);

  if (!configured) {
    return (
      <div className="flex flex-1 items-center justify-center p-4 text-center text-sm text-[var(--color-text-secondary)]">
        {t('chat:ERRORS.NOT_CONFIGURED', {
          defaultValue: 'The assistant is not available in this environment yet.',
        })}
      </div>
    );
  }

  if (!ready) {
    return (
      <div className="flex flex-1 items-center justify-center text-sm text-[var(--color-text-secondary)]">
        {t('chat:MESSAGES.LOADING', { defaultValue: 'Loading assistant…' })}
      </div>
    );
  }

  const entryFor = (actionType: string): ResolvedActionCapability =>
    capabilities?.actions.find((a) => a.type === actionType) ?? {
      type: actionType,
      label: actionType,
      description: '',
      payloadSchema: {},
      plane: 'navigation',
      gate: 'confirm',
      autoApplyMs: null,
      arrivalPath: null,
      surface: 'inline',
      channel: 'data',
      supersedes: [],
      customRenderer: null,
    };

  const blockedReason = composerBlockedReason(chatOptions.data, t);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PendingPromptSender
        sessionId={sessionId}
        blockedReason={blockedReason}
        optionsSettled={!chatOptions.isPending}
      />
      <AssistantThread
        uiActionRenderer={uiActionRenderer}
        composerBlockedReason={blockedReason}
        density={density}
        composerToolbar={
          <>
            <ToolsButton sessionId={sessionId} />
            <ModelChip sessionId={sessionId} />
          </>
        }
      />
      {/*
        Proposed actions, outside the thread on purpose.
        A card rendered inside the transcript is replaced out of existence the
        moment the next run imports a messages snapshot, which took an unclicked
        Apply with it. Here the card persists until it is applied or dismissed,
        however many messages follow, and stays in view without scrolling back.
      */}
      {sessionId && proposals.length > 0 ? (
        <div className="max-h-64 shrink-0 overflow-y-auto border-t border-[var(--color-border)] px-3 pb-1">
          {proposals.map((proposal) => (
            <div key={proposal.actionId} className="relative">
              <GenericActionCard
                data={{
                  actionId: proposal.actionId,
                  actionType: proposal.actionType,
                  payload: proposal.payload,
                  summary: proposal.summary,
                }}
                entry={entryFor(proposal.actionType)}
                applied={proposal.outcome === 'applied'}
                onApply={() => {
                  onApplyAction(
                    {
                      actionId: proposal.actionId,
                      actionType: proposal.actionType,
                      payload: proposal.payload,
                      summary: proposal.summary,
                    },
                    capabilities?.actions.find((a) => a.type === proposal.actionType)
                  );
                  markApplied(sessionId, proposal.actionId);
                }}
              />
              <button
                type="button"
                onClick={() => dismiss(sessionId, proposal.actionId)}
                aria-label={t('chat:ACTIONS.DISMISS', { defaultValue: 'Dismiss proposal' })}
                className="absolute top-2 right-2 rounded p-1 text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
              >
                <X className="h-3 w-3" aria-hidden />
              </button>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export type { UiActionData };
