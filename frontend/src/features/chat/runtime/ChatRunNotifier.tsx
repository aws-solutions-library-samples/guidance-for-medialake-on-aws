/**
 * ChatRunNotifier — turns AGENT run completion into the unread/notification UX.
 *
 * Signal: the AG-UI protocol `RUN_FINISHED` event, observed through
 * `AbstractAgent.subscribe()` on our own `MediaLakeAgUiAgent`.
 *
 * Why not assistant-ui's `thread.runEnd`: that event fires when a run
 * "completed, errored, OR WAS CANCELLED", and leaving the conversation cancels
 * the in-flight run — so it raised a completion notification before the agent
 * had answered. It also reports assistant-ui's INTERNAL thread id, which is not
 * our chat session id, so the flagged id matched no session row (the badge
 * counted an unread that no dot could render).
 *
 * `RUN_FINISHED` is emitted by the SERVER, so a client-side cancel/abort cannot
 * produce it, and the subscription is bound to the agent instance — which we
 * construct per chat session — so the session id is unambiguous. Errors and
 * client-side failures arrive on separate hooks and deliberately do NOT notify.
 */
import { useCallback, useEffect, useRef } from 'react';
import { useAuiEvent } from '@assistant-ui/react';
import { toast } from '@/config/design-system';
import { i18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useChatActions, useChatViewVisible, useActiveSessionId, useChatSessions } from '../store';
import type { MediaLakeAgUiAgent } from './MediaLakeAgUiAgent';
import { messageText, derivePreview, deriveTitle } from '../utils/sessionMeta';
import { getIdentityEpoch } from '../store/chatStore';

interface ChatRunNotifierProps {
  /** The chat session this runtime/agent instance belongs to. */
  sessionId: string | null;
  /** The agent whose AG-UI protocol events drive the notification. */
  agent: MediaLakeAgUiAgent | null;
}

export function ChatRunNotifier({ sessionId, agent }: ChatRunNotifierProps) {
  const actions = useChatActions();
  const chatViewVisible = useChatViewVisible();
  const activeSessionId = useActiveSessionId();
  const sessions = useChatSessions();

  // Snapshot the inputs the event callback needs, so the subscription is
  // registered once per agent/session rather than re-created on every render.
  const viewRef = useRef({ chatViewVisible, activeSessionId, sessions, sessionId });
  useEffect(() => {
    viewRef.current = { chatViewVisible, activeSessionId, sessions, sessionId };
  }, [chatViewVisible, activeSessionId, sessions, sessionId]);

  /** Flag + toast for a genuinely completed agent turn. */
  const notifyCompleted = useCallback(
    (targetId: string) => {
      const {
        chatViewVisible: watchingView,
        activeSessionId: activeId,
        sessions: list,
      } = viewRef.current;

      // The user is looking at this exact conversation — they can see the answer.
      if (watchingView && activeId === targetId) {
        logger.debug('[Chat] run finished while user is viewing it — no notification', {
          sessionId: targetId,
        });
        return;
      }

      actions.markSessionUnread(targetId);

      const session = list.find((s) => s.id === targetId);
      const title = session?.title || i18n.t('chat:SESSIONS.DEFAULT_TITLE');
      try {
        toast(i18n.t('chat:NOTIFY.COMPLETED_TITLE'), {
          description: i18n.t('chat:NOTIFY.COMPLETED_BODY', { title }),
          action: {
            label: i18n.t('chat:NOTIFY.VIEW'),
            onClick: () => {
              actions.openChat();
              actions.selectSession(targetId);
              actions.clearSessionUnread(targetId);
            },
          },
        });
      } catch (e) {
        // A toast failure must never break the run lifecycle.
        logger.warn('[Chat] Failed to raise completion toast', { error: e });
      }
    },
    [actions]
  );

  /**
   * Keep the session list's derived metadata in sync with the live message
   * stream. The AG-UI runtime owns messages, so the store's legacy `addMessage`
   * (which used to set these) never runs — leaving every row reading
   * "New Conversation / No messages yet". We derive them from the subscriber's
   * message snapshot instead:
   *  - preview: the latest message's text (what the row's second line shows);
   *  - messageCount: the number of messages in the thread;
   *  - title: the first user message, but only while the session still has the
   *    placeholder title. Persisted via renameSession so it survives a reload.
   */
  const syncSessionMeta = useCallback(
    (
      targetId: string,
      messages: ReadonlyArray<{ role?: string; content?: unknown }>,
      options?: { allowTitle?: boolean }
    ) => {
      if (!messages?.length) return;

      const last = [...messages].reverse().find((m) => messageText(m.content));
      const preview = last ? derivePreview(messageText(last.content)) : undefined;
      actions.updateSessionMeta(targetId, { preview, messageCount: messages.length });

      // Auto-title from the first user message, once, while still untitled.
      // Only attempted after the run finishes: renaming persists to the server,
      // and a brand-new session is not registered there until its first run has
      // gone through — renaming earlier 404s and the title would not survive a
      // reload. Uses the explicit placeholder flag; the title comparison is only
      // a fallback for sessions that predate the flag.
      if (!options?.allowTitle) return;
      const current = viewRef.current.sessions.find((s) => s.id === targetId);
      const stillPlaceholder =
        current?.titleIsPlaceholder === true ||
        !current?.title ||
        current.title === i18n.t('chat:SESSIONS.DEFAULT_TITLE');
      if (current && stillPlaceholder) {
        const firstUser = messages.find((m) => m.role === 'user' && messageText(m.content));
        const derived = firstUser ? deriveTitle(messageText(firstUser.content)) : '';
        if (derived) actions.renameSession(targetId, derived);
      }
    },
    [actions]
  );

  // ── AG-UI protocol subscription: the authoritative run lifecycle ──────────
  useEffect(() => {
    if (!agent || !sessionId) return undefined;
    // A run that finishes after the signed-in user or the tenant changed belongs to the old one:
    // it flags and renames nothing in the new one.
    const identity = getIdentityEpoch();
    const changed = () => identity !== getIdentityEpoch();

    const sub = agent.subscribe({
      onRunStartedEvent: ({ event, messages }) => {
        logger.debug('[ChatRun] RUN_STARTED', {
          sessionId,
          eventThreadId: event.threadId,
          runId: event.runId,
        });
        // The user's message is already in the snapshot — show it immediately.
        syncSessionMeta(sessionId, messages);
      },

      onRunFinishedEvent: (params) => {
        const { event, outcome, messages } = params;
        logger.debug('[ChatRun] RUN_FINISHED', {
          sessionId,
          eventThreadId: event.threadId,
          runId: event.runId,
          outcome,
        });
        // Refresh the row with the agent's reply regardless of outcome. Titles
        // are derived here (not on run start) so the rename reaches a session
        // that the server has definitely registered.
        if (changed()) return;
        syncSessionMeta(sessionId, messages, { allowTitle: true });
        // Only a successful completion is "the agent answered you". An
        // `interrupt` outcome means the run is paused awaiting input, which is
        // not a finished turn.
        if (outcome !== 'success') return;
        notifyCompleted(sessionId);
      },

      onRunErrorEvent: ({ event }) => {
        // Server-side run error — not a completed answer, so no notification.
        logger.debug('[ChatRun] RUN_ERROR', { sessionId, message: event.message });
      },

      onRunFailed: ({ error }) => {
        // Client-side failure, including the abort that happens when a run is
        // cancelled (e.g. the user navigates away). Deliberately no notification
        // — this is exactly the case that produced the premature unread dot.
        logger.debug('[ChatRun] run failed/aborted (no notification)', {
          sessionId,
          error: error?.message,
        });
      },

      onRunFinalized: () => {
        logger.debug('[ChatRun] run finalized', { sessionId });
      },
    });

    return () => sub.unsubscribe();
  }, [agent, sessionId, notifyCompleted, syncSessionMeta]);

  // assistant-ui's own end-of-run event, logged (never acted on) to make the
  // cancel-vs-complete distinction and the internal-vs-session id difference
  // visible in the console when investigating notification behaviour.
  useAuiEvent(
    'thread.runEnd',
    useCallback(({ threadId }: { threadId: string }) => {
      logger.debug('[ChatRun] assistant-ui thread.runEnd (diagnostic, not acted on)', {
        sessionId: viewRef.current.sessionId,
        eventThreadId: threadId,
        idsMatch: threadId === viewRef.current.sessionId,
      });
    }, [])
  );

  return null;
}
