/**
 * StatusPill — the single source of truth for execution/node status.
 *
 * Net-new shared component that REPLACES ExecutionStatusBadge and reconciles the
 * divergent status maps (ExecutionStatusBadge, ExecutionOverlay, AINode) into one.
 * Renders the full 8-state node enum as color + icon + text — NEVER color-only
 * (WCAG 2.1 AA + colorblind). De-emphasis (skipped/off-path) is a dashed border
 * + a muted-but-AA token, never container opacity. `running` shows a spinner;
 * `reused` renders a read-only "Reused" tag.
 */

import {
  CircleDashed,
  CheckCircle2,
  XCircle,
  Clock,
  Ban,
  MinusCircle,
  RefreshCcw,
} from 'lucide-react';
import { Badge, Spinner, type BadgeVariant } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ExecutionStatus, NodeStatus } from '../types';

type IconComp = typeof CircleDashed;

interface StatusStyle {
  variant: BadgeVariant;
  Icon: IconComp | null; // null → spinner (running)
  dashed?: boolean;
}

// One icon per status, everywhere (a colorblind/icon-reliant user must never
// confuse pending with timed_out — distinct glyphs).
const STATUS_STYLE: Record<NodeStatus, StatusStyle> = {
  pending: { variant: 'default', Icon: CircleDashed },
  running: { variant: 'primary', Icon: null },
  succeeded: { variant: 'success', Icon: CheckCircle2 },
  failed: { variant: 'danger', Icon: XCircle },
  skipped: { variant: 'default', Icon: MinusCircle, dashed: true },
  timed_out: { variant: 'warning', Icon: Clock },
  aborted: { variant: 'default', Icon: Ban },
  reused: { variant: 'default', Icon: RefreshCcw },
};

export interface StatusPillProps {
  /** Accepts the node enum or the execution enum (a subset + legacy `cached`). */
  status: NodeStatus | ExecutionStatus;
  /** Optional extra content (e.g. a thin progress meter for running rows). */
  className?: string;
}

/** Normalize an execution-level status to the canonical node enum (cached→reused). */
function toNodeStatus(status: NodeStatus | ExecutionStatus): NodeStatus {
  return status === 'cached' ? 'reused' : (status as NodeStatus);
}

/**
 * Render a status as color + icon + text. The text label never truncates
 * (the "+ text" rule; FR labels run longer).
 */
export function StatusPill({ status, className }: StatusPillProps) {
  const { t } = useI18n('workflows');
  const nodeStatus = toNodeStatus(status);
  const style = STATUS_STYLE[nodeStatus] ?? STATUS_STYLE.pending;
  const label = t(`PIPELINES.EXECUTIONS.STATUS.${nodeStatus.toUpperCase()}`);

  return (
    <Badge
      variant={style.variant}
      className={[
        'inline-flex items-center gap-1.5 whitespace-nowrap',
        style.dashed ? 'border-dashed' : '',
        className ?? '',
      ]
        .filter(Boolean)
        .join(' ')}
      // Belt-and-suspenders: the text is always present, but announce the
      // status for assistive tech even if the label is visually compacted.
      aria-label={label}
    >
      {status === 'running' ? (
        <Spinner size="sm" aria-hidden="true" />
      ) : (
        style.Icon && <style.Icon size={14} aria-hidden="true" className="shrink-0" />
      )}
      <span>{label}</span>
    </Badge>
  );
}
