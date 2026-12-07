/**
 * NodeStateBadge — a small mark on a canvas node that declares pipeline state.
 * Its tooltip names the scopes; the node's settings list the slots.
 */

import { Database } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import type { NodeStateDeclaration } from '../api/nodeTypes';
import { declaredStateScopes } from '../utils/nodeState';

export function NodeStateBadge({
  declaration,
}: {
  declaration: NodeStateDeclaration | null | undefined;
}) {
  const { t } = useI18n('workflows');
  const scopes = declaredStateScopes(declaration);
  if (scopes.length === 0) return null;
  const label = t('STATE.NODE_BADGE', {
    scopes: scopes.map((s) => t(`STATE.SCOPE_${toKeySegment(s)}`)).join(', '),
  });
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className="mt-px flex-shrink-0 text-wf-text-muted"
      data-testid="node-state-badge"
    >
      <Database className="h-3.5 w-3.5" aria-hidden />
    </span>
  );
}
