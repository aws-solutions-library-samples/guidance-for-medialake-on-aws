/**
 * The bodies of the panel's two fixed tabs.
 *
 * - Activity: every tool call of the conversation as one `StepRow`, the same row the thread
 *   draws. A call that made a results tab has an "N results" link that opens that tab.
 * - Generated: the conversation's generated outputs, each drawn by the chat's own
 *   `GeneratedMediaOutput` (preview, Save).
 */
import { GeneratedMediaOutput } from '@/features/chat/parts/GeneratedMediaPart';
import { StepRow } from '@/features/chat/components/StepRow';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { ActivityItem } from './panelRules';
import { useGeneratedMedia } from './useGeneratedMedia';

export function ActivityList({
  items,
  tabOf,
  onOpenTab,
}: {
  items: readonly ActivityItem[];
  /** The tab a call's results are in, when it has one. */
  tabOf: (callId: string) => string | undefined;
  onOpenTab: (tabId: string) => void;
}) {
  const st = useSpaceT();
  if (items.length === 0) {
    return <p className="text-sm text-[var(--color-text-secondary)]">{st('ACTIVITY.EMPTY')}</p>;
  }
  return (
    <ol
      aria-label={st('RESULTS.ACTIVITY')}
      className="flex flex-col divide-y divide-[var(--surface-border)]"
    >
      {items.map((item, index) => {
        const tabId = tabOf(item.id);
        const args = Object.keys(item.args).length > 0 ? JSON.stringify(item.args, null, 2) : '';
        return (
          // The index is in the key: a call id is the agent's, and two may repeat.
          <li key={`${index}:${item.id}`} data-call-id={item.id}>
            <StepRow
              label={item.label}
              detail={item.detail}
              status={item.status}
              onOpenResults={tabId ? () => onOpenTab(tabId) : undefined}
            >
              {args ? (
                <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-[var(--color-surface-variant)] p-2 text-[11px] text-[var(--color-text-tertiary)]">
                  {args}
                </pre>
              ) : null}
            </StepRow>
          </li>
        );
      })}
    </ol>
  );
}

export function GeneratedList() {
  const st = useSpaceT();
  // Read only while this tab is shown (it needs the chat runtime).
  const items = useGeneratedMedia();
  if (items.length === 0) {
    return <p className="text-sm text-[var(--color-text-secondary)]">{st('GENERATED.EMPTY')}</p>;
  }
  return (
    <ul aria-label={st('RESULTS.GENERATED')} className="flex flex-col gap-3">
      {items.map((item) => (
        <li key={`${item.jobId}:${item.storageKey ?? ''}`}>
          <GeneratedMediaOutput
            jobId={item.jobId}
            storageKey={item.storageKey}
            jobStatus={item.jobStatus}
          />
        </li>
      ))}
    </ul>
  );
}
