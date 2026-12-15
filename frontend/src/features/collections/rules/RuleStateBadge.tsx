/** RuleStateBadge: a rule's state in words and tone, never colour alone. */

import { AlertCircle, CheckCircle2, Clock, Loader2, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, type BadgeVariant } from '@/shared/components/ui/primitives';
import type { RuleState } from '../types';

const VARIANT: Record<RuleState, BadgeVariant> = {
  pending: 'default',
  backfilling: 'primary',
  ready: 'success',
  failed: 'danger',
  deleting: 'warning',
};

const ICON = {
  pending: Clock,
  backfilling: Loader2,
  ready: CheckCircle2,
  failed: AlertCircle,
  deleting: Trash2,
} as const;

export function RuleStateBadge({ state }: { state: RuleState }) {
  const { t } = useI18n(['collections']);
  const Icon = ICON[state];
  return (
    <Badge variant={VARIANT[state]} data-testid="rule-state" data-state={state}>
      <Icon
        className={`mr-1 h-3 w-3 ${state === 'backfilling' ? 'animate-spin motion-reduce:animate-none' : ''}`}
        aria-hidden="true"
      />
      {t(`SMART.STATE.${state.toUpperCase()}`)}
    </Badge>
  );
}
