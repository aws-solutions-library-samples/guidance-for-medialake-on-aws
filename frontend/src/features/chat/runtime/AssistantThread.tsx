/**
 * AssistantThread — the chat thread on assistant-ui headless primitives, drawn with the
 * app's own tokens.
 *
 * Behavior (streaming, branching, retry, auto-scroll, cancellation) comes from the
 * primitives and the AG-UI runtime; the look is ours. Reading layout: a centred column of
 * at most 760 px in whatever width the view gets, user messages in a bubble on the right,
 * assistant text with no bubble and no avatar. Consecutive assistant messages show as ONE
 * turn with one "Worked for N s · K steps" line (see `thread/turns.ts`). Tool calls render
 * as step rows (`thread/ToolStep.tsx`); UI actions arrive as `ui_action` data parts (wired
 * in AssistantActionRenderers).
 */
import { useMemo, type ReactNode } from 'react';
import { ThreadPrimitive, useAuiState, type DataMessagePartComponent } from '@assistant-ui/react';
import { ArrowDown } from 'lucide-react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { RunStatusNotice } from '../components/RunStatusNotice';
import {
  GeneratedMediaIndexContext,
  generatedMediaSignature,
  indexGeneratedMedia,
  parseSignature,
} from '../parts/generatedMediaIndex';
import {
  AssistantMessage,
  DensityContext,
  EditComposer,
  UiActionRendererContext,
  UserMessage,
  type ThreadDensity,
} from '../thread/ThreadParts';
import { ThreadComposer } from '../thread/ThreadComposer';
import { ThreadLiveRegion } from '../thread/ThreadLiveRegion';
import { TurnShell } from '../thread/TurnShell';
import { groupTurns, parseShape, shapeSignature } from '../thread/turns';

const MESSAGE_COMPONENTS = { UserMessage, AssistantMessage, EditComposer };

/**
 * Which media.generated part shows each output, across the whole thread.
 * Selected as a string so the selector returns an equal value for an equal state.
 */
function GeneratedMediaIndexProvider({ children }: { children: ReactNode }) {
  const signature = useAuiState((s) => generatedMediaSignature(s.thread.messages));
  const index = useMemo(() => indexGeneratedMedia(parseSignature(signature)), [signature]);
  return (
    <GeneratedMediaIndexContext.Provider value={index}>
      {children}
    </GeneratedMediaIndexContext.Provider>
  );
}

/**
 * Every message, grouped into turns at display time. Each message keeps its own
 * `MessagePrimitive.Root` (and so its `data-message-id` node), whatever the grouping.
 */
function TurnList() {
  const signature = useAuiState((s) => shapeSignature(s.thread.messages));
  const turns = useMemo(() => groupTurns(parseShape(signature)), [signature]);
  return (
    <>
      {turns.map((turn) =>
        turn.kind === 'single' ? (
          <ThreadPrimitive.MessageByIndex
            key={turn.id}
            index={turn.index}
            components={MESSAGE_COMPONENTS}
          />
        ) : (
          <TurnShell key={turn.ids[0]} indices={turn.indices}>
            {turn.indices.map((index, position) => (
              <ThreadPrimitive.MessageByIndex
                key={turn.ids[position]}
                index={index}
                components={MESSAGE_COMPONENTS}
              />
            ))}
          </TurnShell>
        )
      )}
    </>
  );
}

export function AssistantThread({
  uiActionRenderer,
  composerToolbar,
  composerBlockedReason,
  density = 'comfortable',
}: {
  uiActionRenderer?: DataMessagePartComponent;
  /** Controls in the composer's bottom row: the Tools and Model chips. */
  composerToolbar?: ReactNode;
  /** Set when no model is allowed; the composer is disabled with this note. */
  composerBlockedReason?: string;
  /** `compact` is for Console's 360 to 600 px panel. Chosen by the host, not by window width. */
  density?: ThreadDensity;
}) {
  const { t } = useI18n(['chat']);
  const compact = density === 'compact';
  return (
    <DensityContext.Provider value={density}>
      <UiActionRendererContext.Provider value={uiActionRenderer}>
        <ThreadPrimitive.Root data-density={density} className="flex h-full min-h-0 flex-col">
          <ThreadPrimitive.Viewport className="min-h-0 flex-1 overflow-y-auto">
            <div
              className={clsx(
                'mx-auto flex w-full max-w-[760px] flex-col',
                compact ? 'gap-4 px-4 py-3' : 'gap-5 px-6 py-6'
              )}
            >
              <ThreadPrimitive.Empty>
                <p className="py-12 text-center text-sm text-[var(--color-text-secondary)]">
                  {t('chat:MESSAGES.WELCOME_HINT', {
                    defaultValue: 'How can I help with your media today?',
                  })}
                </p>
              </ThreadPrimitive.Empty>
              <GeneratedMediaIndexProvider>
                <TurnList />
              </GeneratedMediaIndexProvider>
            </div>
          </ThreadPrimitive.Viewport>

          <div className={clsx('relative shrink-0', compact ? 'px-3 pb-3' : 'px-6 pb-4')}>
            <div className="mx-auto w-full max-w-[760px]">
              <ThreadPrimitive.ScrollToBottom
                aria-label={t('chat:THREAD.SCROLL_TO_END', { defaultValue: 'Scroll to latest' })}
                className="absolute -top-10 left-1/2 flex h-8 w-8 -translate-x-1/2 items-center justify-center rounded-full border border-[var(--surface-raised-border)] bg-[var(--surface-raised-bg)] text-[var(--color-text-secondary)] shadow-md hover:text-[var(--color-text)] disabled:hidden"
              >
                <ArrowDown aria-hidden="true" className="h-4 w-4" />
              </ThreadPrimitive.ScrollToBottom>
              <RunStatusNotice />
              <ThreadComposer
                blockedReason={composerBlockedReason}
                toolbar={composerToolbar}
                density={density}
              />
            </div>
          </div>
          <ThreadLiveRegion />
        </ThreadPrimitive.Root>
      </UiActionRendererContext.Provider>
    </DensityContext.Provider>
  );
}
