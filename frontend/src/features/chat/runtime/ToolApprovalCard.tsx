/**
 * Approval card for a tool call the server paused before executing.
 *
 * The backend gates mutating tools with ag-ui-strands' `interrupt_on_call`, so the
 * run stops BEFORE the write and waits. The user sees the real tool arguments —
 * not a model-written description of them — and nothing is written until they
 * approve. Declining resumes the run without executing the tool.
 *
 * Rendering rules worth keeping:
 * - The action is described from `args`, the actual payload the tool would receive.
 *   Never re-render the assistant's prose as the thing being approved; the prose is
 *   not what executes.
 * - `_`-prefixed option kinds are never auto-resolved by the library, so they must
 *   be answered with an explicit `approved` value. We send `approved` alongside
 *   `optionId` for every option, which is correct for both plain and custom kinds.
 * - Once `approved` is set or a `resolution` is recorded the gate is closed and
 *   `respondToApproval` must not be called again; the card renders its outcome
 *   instead of buttons.
 * - The card appears as soon as `RUN_FINISHED` reports the interrupt, but the run
 *   is not over until the stream closes, and the runtime keeps it open after that
 *   event while it reports cost and completion. assistant-ui refuses a response
 *   while a run is in progress ("a run is already in progress") and reports the
 *   refusal only to the runtime's onError, so a click in that window used to do
 *   nothing at all. A decision made then is held and sent when the run settles.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  useAuiState,
  type ToolApprovalOption,
  type ToolCallMessagePartComponent,
} from '@assistant-ui/react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { toolLabel } from '../utils/toolLabel';
import { useFocusComposerAfter } from './composerFocus';

/** Fallback decisions when the server supplies no explicit options. */
const DEFAULT_OPTIONS: readonly ToolApprovalOption[] = [
  { id: 'allow-once', kind: 'allow-once', label: 'Approve' },
  { id: 'reject-once', kind: 'reject-once', label: 'Decline' },
];

/** Whether a decision class means "run the tool". */
function isApproval(kind: string): boolean {
  return kind === 'allow-once' || kind === 'allow-always';
}

/**
 * Whether the thread's run is still open. False where there is no thread to ask
 * (the card rendered outside a runtime), which is the old behaviour: send at once.
 */
function useThreadRunning(): boolean {
  return useAuiState((s) => {
    try {
      return Boolean(s.thread.isRunning);
    } catch {
      return false;
    }
  });
}

/** Pretty-print the tool arguments the user is being asked to approve. */
function formatArgs(args: unknown): string {
  if (args == null) return '';
  if (typeof args === 'string') return args;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

export const ToolApprovalCard: ToolCallMessagePartComponent = ({
  toolName,
  args,
  approval,
  respondToApproval,
}) => {
  const { t } = useI18n(['chat']);
  const [decision, setDecision] = useState<ToolApprovalOption | null>(null);

  // Server-supplied options are the authoritative list assistant-ui validates an
  // `optionId` against. When the server sends none we render a synthetic allow/deny
  // pair, and those ids exist only in this file — sending one back is rejected with
  // `Tool approval has no option with id "allow-once"`. So the synthetic path must
  // answer with `approved` alone, which the response union allows.
  const serverOptions = approval?.options?.length ? approval.options : undefined;
  const options = useMemo(() => serverOptions ?? DEFAULT_OPTIONS, [serverOptions]);

  // The gate is open only while no decision and no terminal resolution exist.
  const open = approval != null && approval.approved === undefined && !approval.resolution;

  const running = useThreadRunning();

  // The answered card leaves no button to hold the focus: the message box takes it.
  const answered = useFocusComposerAfter(open);

  // The chosen decision, from the click until it has been sent. It is sent as soon as the
  // paused run's stream has finished closing, so one made while `running` waits here.
  const respond = useCallback(
    (option: ToolApprovalOption) => {
      if (!open || !respondToApproval) return;
      answered();
      setDecision(option);
    },
    [open, respondToApproval, answered]
  );

  const sentDecision = useRef<ToolApprovalOption | null>(null);
  useEffect(() => {
    if (!decision || running || !open || !respondToApproval) return;
    if (sentDecision.current === decision) return;
    sentDecision.current = decision;
    const approved = isApproval(String(decision.kind));
    void (async () => {
      try {
        await respondToApproval(serverOptions ? { optionId: decision.id, approved } : { approved });
      } finally {
        setDecision(null);
      }
    })();
  }, [decision, running, open, respondToApproval, serverOptions]);

  // Renders only while the gate is open. Once a decision or a terminal resolution is
  // recorded, ToolFallback shows the normal tool card — which carries the result,
  // including the "user denied approval" result — so there is no resolved state to
  // render here.
  if (!open) return null;

  const argsText = formatArgs(args);

  return (
    <div
      className="my-2 min-w-0 max-w-full overflow-hidden rounded-lg border border-[var(--color-warning)]/50 bg-[var(--color-warning)]/5 px-3 py-2.5 text-xs"
      role="group"
      aria-label={t('chat:APPROVAL.LABEL', { defaultValue: 'Approval required' })}
    >
      <div className="flex items-center gap-2 font-medium text-[var(--color-text)]">
        {/* A language-neutral glyph, and already hidden from assistive tech — the
            adjacent title carries the meaning. Same precedent as the ⎋/↑/↓ keycaps
            in CommandPalette. */}
        {/* eslint-disable-next-line i18next/no-literal-string */}
        <span aria-hidden="true">⚠️</span>
        <span>{t('chat:APPROVAL.TITLE', { defaultValue: 'Approval required' })}</span>
      </div>

      <p className="mt-1 text-[var(--color-text-secondary)]">
        {t('chat:APPROVAL.BODY', { defaultValue: 'The assistant wants to run' })}{' '}
        {/* Friendly label; the raw identifier stays available for support. */}
        <span className="font-medium text-[var(--color-text)]" title={toolName}>
          {toolLabel(toolName)}
        </span>
        . {t('chat:APPROVAL.NOTHING_YET', { defaultValue: 'Nothing has been changed yet.' })}
      </p>

      {argsText ? (
        <pre className="mt-2 max-h-40 overflow-auto rounded bg-[var(--color-surface-variant)]/60 p-2 font-mono text-[11px] text-[var(--color-text-secondary)]">
          {argsText}
        </pre>
      ) : null}

      <div className="mt-2.5 flex flex-wrap gap-2">
        {options.map((option) => {
          const approve = isApproval(String(option.kind));
          return (
            <button
              key={option.id}
              type="button"
              disabled={decision !== null}
              onClick={() => respond(option)}
              title={option.description}
              className={clsx(
                'rounded px-2.5 py-1 font-medium transition-colors disabled:opacity-50',
                approve
                  ? 'bg-[var(--color-primary)] text-white hover:opacity-90'
                  : 'border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)]'
              )}
            >
              {decision?.id === option.id
                ? t('chat:APPROVAL.WORKING', { defaultValue: 'Working…' })
                : (option.label ?? option.id)}
            </button>
          );
        })}
      </div>
    </div>
  );
};
