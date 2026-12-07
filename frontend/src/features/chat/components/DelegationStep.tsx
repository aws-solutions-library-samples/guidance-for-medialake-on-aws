/**
 * Delegation row: a delegate_to_capability or get_delegation_result step.
 * It names the capability and the child's status, and links to the
 * child run's detail, where the child's own steps are. The child run id
 * comes from the tool result; the model never chose it.
 */

import { Link } from '@tanstack/react-router';
import { GitBranch } from 'lucide-react';

import { useI18n } from '@/i18n';

import { delegationView } from '../utils/steps';

export function DelegationStep({
  toolName,
  args,
  result,
  running,
}: {
  toolName: string;
  args: unknown;
  result: unknown;
  running: boolean;
}) {
  const { t } = useI18n(['chat']);
  const view = delegationView(args, result);
  const reading = toolName.endsWith('get_delegation_result');
  const title = reading
    ? t('chat:STEPS.DELEGATION_CHECK', { defaultValue: 'Checked the delegated task' })
    : t('chat:STEPS.DELEGATED', {
        capability: view.capability ?? '',
        defaultValue: 'Delegated to {{capability}}',
      });
  const status = running
    ? t('chat:STEPS.RUNNING', { defaultValue: 'running' })
    : view.status
      ? t(`chat:STEPS.CHILD_${view.status.replace(/-/g, '_').toUpperCase()}`, {
          defaultValue: view.status,
        })
      : '';

  return (
    <div className="my-1 flex items-center gap-2 text-xs text-[var(--color-text)]" role="group">
      <GitBranch aria-hidden="true" className="h-3.5 w-3.5 text-[var(--color-text-tertiary)]" />
      <span className="font-medium">{title}</span>
      {status && <span className="text-[var(--color-text-secondary)]">· {status}</span>}
      {view.childRunId && (
        <Link
          to="/workflows/agents/runs/$runId"
          params={{ runId: view.childRunId }}
          className="ml-auto text-[var(--color-primary)] hover:underline"
        >
          {t('chat:STEPS.OPEN_CHILD', { defaultValue: 'Open the delegated run' })}
        </Link>
      )}
    </div>
  );
}
