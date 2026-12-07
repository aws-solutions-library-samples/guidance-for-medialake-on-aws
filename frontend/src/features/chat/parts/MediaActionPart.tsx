/**
 * The `media.action` part: an action the agent proposes for the browser to apply
 * (navigate, open a drawer, set a filter, a canvas change set, ...).
 *
 * The run contract streams Media Lake content only as `ml.part` CUSTOM events, so a
 * proposed action arrives as this part (`uiActionKey` = the action type, `arguments` =
 * its payload). Like the `ui_action` data part it replaces, it RECORDS the proposal
 * and renders nothing itself: the card is drawn by AssistantChatView from the
 * proposed-actions store, because a part does not survive the next run's messages
 * snapshot. Recording is idempotent per `actionId`.
 */
import { useEffect } from 'react';
import { useActiveSessionId } from '../store/chatStore';
import { useProposedActionsActions } from '../store/proposedActionsStore';
import type { PartProps } from './partRegistry';

const asString = (v: unknown): string => (typeof v === 'string' ? v : '');

export function MediaActionPart({ part }: PartProps) {
  const sessionId = useActiveSessionId();
  const { record } = useProposedActionsActions();
  const actionId = asString(part.payload.actionId);
  const actionType = asString(part.payload.uiActionKey);
  const args = part.payload.arguments;
  const summary = asString(part.payload.summary);

  useEffect(() => {
    if (!sessionId || !actionId || !actionType) return;
    record(sessionId, {
      actionId,
      actionType,
      payload: args && typeof args === 'object' ? (args as Record<string, unknown>) : {},
      summary: summary || undefined,
    });
  }, [sessionId, actionId, actionType, args, summary, record]);

  return null;
}
