/** The agent status pill shared by the list and detail. */
import type { TranslateFn } from '@/i18n';
import type { AgentStatus } from '../types';

const STATUS_KEYS: Record<AgentStatus, string> = {
  draft: 'LIST.STATUS_DRAFT',
  active: 'LIST.STATUS_ACTIVE',
  disabled: 'LIST.STATUS_DISABLED',
  retired: 'LIST.STATUS_RETIRED',
};

const STATUS_COLORS: Record<AgentStatus, string> = {
  draft: 'bg-surface-variant text-text-secondary',
  active: 'bg-success/20 text-success',
  disabled: 'bg-warning/20 text-warning',
  retired: 'bg-danger/20 text-danger',
};

function statusLabel(status: AgentStatus, t: TranslateFn): string {
  return t(STATUS_KEYS[status] ?? 'LIST.STATUS_DRAFT');
}

export function AgentStatusBadge({ status, t }: { status: AgentStatus; t: TranslateFn }) {
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium ${STATUS_COLORS[status] ?? STATUS_COLORS.draft}`}
    >
      {statusLabel(status, t)}
    </span>
  );
}
