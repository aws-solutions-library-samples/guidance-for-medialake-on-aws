/**
 * The card a browser-run tool shows before it acts (`toolConfirm.ts`): what it is about
 * to do, with Approve and Decline, and "don't ask again in this chat" when offered.
 * Styled like the server approval card so the two read as the same thing.
 */
import { useState } from 'react';
import { useI18n } from '@/i18n';
import { answerToolAction, usePendingConfirm } from './toolConfirm';

export function ToolConfirmCard({ toolCallId }: { toolCallId: string | undefined }) {
  const { t } = useI18n('chat');
  const pending = usePendingConfirm(toolCallId);
  const [remember, setRemember] = useState(false);
  if (!pending || !toolCallId) return null;
  return (
    <div
      className="my-2 min-w-0 max-w-full overflow-hidden rounded-lg border border-[var(--color-warning)]/50 bg-[var(--color-warning)]/5 px-3 py-2.5 text-xs"
      role="group"
      aria-label={t('APPROVAL.LABEL')}
      data-testid="tool-confirm-card"
    >
      <div className="font-medium text-[var(--color-text)]">{pending.title}</div>
      {pending.details.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[var(--color-text-secondary)]">
          {pending.details.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      <p className="mt-1 text-[var(--color-text-secondary)]">{t('APPROVAL.NOTHING_YET')}</p>
      {pending.allowRemember && (
        <label className="mt-2 flex items-center gap-1.5 text-[var(--color-text-secondary)]">
          <input
            type="checkbox"
            checked={remember}
            onChange={(e) => setRemember(e.target.checked)}
          />
          {t('CONFIRM.REMEMBER')}
        </label>
      )}
      <div className="mt-2.5 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => answerToolAction(toolCallId, true, remember)}
          className="rounded bg-[var(--color-primary)] px-2.5 py-1 font-medium text-white hover:opacity-90"
        >
          {pending.approveLabel}
        </button>
        <button
          type="button"
          onClick={() => answerToolAction(toolCallId, false)}
          className="rounded border border-[var(--color-border)] px-2.5 py-1 font-medium text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)]"
        >
          {t('CONFIRM.DECLINE')}
        </button>
      </div>
    </div>
  );
}
