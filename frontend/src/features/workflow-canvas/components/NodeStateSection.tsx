/**
 * NodeStateSection — a state-declaring node's slots in its settings.
 *
 * Lists the pipeline-state slots the node declares with their access, and lets
 * an editor map each slot to a document name (`state_documents`): two steps that
 * name the same document share it. Also names the node's step, execution and
 * trigger state. Validation (`PIPE_050`, `PIPE_038`) runs on Save.
 */

import { Database, Lock } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Input } from '@/shared/components/ui/primitives';
import type { NodeStateDeclaration } from '../api/nodeTypes';
import { declaredStateScopes } from '../utils/nodeState';

export interface NodeStateSectionProps {
  declaration: NodeStateDeclaration | null | undefined;
  documents: Record<string, string>;
  onDocumentChange: (slot: string, name: string) => void;
}

export function NodeStateSection({
  declaration,
  documents,
  onDocumentChange,
}: NodeStateSectionProps) {
  const { t } = useI18n('workflows');
  if (declaredStateScopes(declaration).length === 0 || !declaration) return null;
  const access = (value: string) => t(`STATE.ACCESS_${toKeySegment(value)}`);
  return (
    <section
      className="flex flex-col gap-2 rounded border border-[var(--color-border)] px-3 py-2"
      aria-label={t('STATE.NODE_SECTION')}
      data-testid="node-state-section"
    >
      <h3 className="flex items-center gap-1.5 text-sm font-medium text-[var(--color-text)]">
        <Database className="h-3.5 w-3.5" aria-hidden />
        {t('STATE.NODE_SECTION')}
      </h3>
      <p className="text-xs text-[var(--color-text-secondary)]">{t('STATE.NODE_SECTION_HINT')}</p>
      {(declaration.pipeline ?? []).map((slot) => (
        <div key={slot.slot} className="flex flex-col gap-0.5">
          <div className="flex items-center gap-1.5 text-xs text-[var(--color-text-secondary)]">
            <span className="font-mono text-[var(--color-text)]">{slot.slot}</span>
            <span>{access(slot.access)}</span>
            {slot.sensitive && (
              <span className="inline-flex items-center gap-0.5">
                <Lock className="h-3 w-3" aria-hidden />
                {t('STATE.SENSITIVE')}
              </span>
            )}
          </div>
          <Input
            label={t('STATE.NODE_SLOT_DOCUMENT', { slot: slot.slot })}
            value={documents[slot.slot] ?? ''}
            placeholder={slot.slot}
            onChange={(name) => onDocumentChange(slot.slot, name)}
            size="sm"
          />
        </div>
      ))}
      {(declaration.pipeline ?? []).length > 0 && (
        <p className="text-xs text-[var(--color-text-secondary)]">{t('STATE.NODE_SLOT_HINT')}</p>
      )}
      <ul className="flex flex-col gap-0.5 text-xs text-[var(--color-text-secondary)]">
        {declaration.step && (
          <li>
            {t('STATE.NODE_STEP_STATE', { version: declaration.step.schemaVersion ?? 1 })}
            {' · '}
            {access(declaration.step.access)}
            {declaration.step.sensitive && ` · ${t('STATE.SENSITIVE')}`}
          </li>
        )}
        {declaration.execution && (
          <li>
            {t('STATE.NODE_EXECUTION_STATE')}
            {' · '}
            {access(declaration.execution.access)}
          </li>
        )}
        {declaration.trigger && (
          <li>
            {t('STATE.NODE_TRIGGER_STATE')}
            {' · '}
            {access('read')}
          </li>
        )}
      </ul>
    </section>
  );
}
