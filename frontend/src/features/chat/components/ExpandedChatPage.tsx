/**
 * ExpandedChatPage at /chat/$sessionId.
 *
 * The same thread and composer as the panel, against the same per-session
 * runtime (ChatRuntimeMount sits above the router outlet), so a streaming
 * answer keeps streaming across expand and collapse. Landmarks: the session
 * list (navigation), the conversation (main), and the media of this chat
 * (complementary).
 */
import { useEffect } from 'react';
import { Link, useNavigate, useRouter } from '@tanstack/react-router';
import { Minimize2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { AssistantChatView } from '../runtime/AssistantChatView';
import { ChatRuntimeBoundary } from '../runtime/ChatRuntimeProvider';
import { useChatRuntimeStatus } from '../runtime/ChatAgentContext';
import { useApplyUiAction } from '../hooks/useApplyUiAction';
import { useActiveSessionId, useChatActions, useChatSessions } from '../store';

export function ExpandedChatPage({ sessionId }: { sessionId: string }) {
  const { t } = useI18n(['chat']);
  const { ready: runtimeReady } = useChatRuntimeStatus();
  const sessions = useChatSessions();
  const activeId = useActiveSessionId();
  const actions = useChatActions();
  const applyAction = useApplyUiAction();
  const navigate = useNavigate();
  const router = useRouter();

  useEffect(() => {
    actions.closeChat();
    void actions.loadSessions();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (activeId !== sessionId) actions.selectSession(sessionId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  const collapse = () => {
    actions.openChat();
    if (window.history.length > 1) router.history.back();
    else void navigate({ to: '/' });
  };

  return (
    <FeatureErrorBoundary feature="ExpandedChat">
      <div className="flex h-full min-h-0 gap-4 p-4">
        <nav
          aria-label={t('chat:SESSIONS.TITLE', { defaultValue: 'Conversations' })}
          className="hidden w-64 shrink-0 flex-col gap-1 overflow-y-auto lg:flex"
        >
          {sessions.map((s) => (
            <Link
              key={s.id}
              to="/chat/$sessionId"
              params={{ sessionId: s.id }}
              aria-current={s.id === sessionId ? 'page' : undefined}
              className="truncate rounded px-2 py-1.5 text-sm aria-[current=page]:font-semibold"
            >
              {s.title || t('chat:SESSIONS.NEW', { defaultValue: 'New Session' })}
            </Link>
          ))}
        </nav>
        <main className="flex min-h-0 flex-1 flex-col rounded-xl border border-[var(--color-border)]">
          <div className="flex items-center justify-end border-b border-[var(--color-border)] p-2">
            <Button
              variant="ghost"
              size="sm"
              onPress={collapse}
              aria-label={t('chat:PANEL.COLLAPSE', { defaultValue: 'Collapse to the panel' })}
            >
              <Minimize2 className="h-4 w-4" />
            </Button>
          </div>
          <div className="flex min-h-0 flex-1 flex-col">
            {/* The assistant-ui provider, exactly as the panel mounts it.
                `AssistantChatView` consumes the assistant-ui runtime context, and
                `ChatRuntimeMount` above the router outlet only CREATES the runtime — it
                does not provide that context. Rendering the view bare therefore threw
                "requires an AuiProvider" and the whole route showed "ExpandedChat Error",
                while the identical view inside the panel worked.
                Gated on `runtimeReady` for the reason `runtimeReadiness.test.tsx` records:
                opening this route directly rendered the thread in the same pass that
                published the session runtime, so the boundary had nothing to provide
                yet. */}
            {runtimeReady ? (
              <ChatRuntimeBoundary
                fallback={
                  <div className="flex flex-1 items-center justify-center" aria-busy="true">
                    <Spinner size="md" />
                  </div>
                }
              >
                <AssistantChatView onApplyAction={applyAction} />
              </ChatRuntimeBoundary>
            ) : (
              // Not configured / still loading: the view renders its own status, the
              // same fallback the panel uses.
              <AssistantChatView onApplyAction={applyAction} />
            )}
          </div>
        </main>
      </div>
    </FeatureErrorBoundary>
  );
}
