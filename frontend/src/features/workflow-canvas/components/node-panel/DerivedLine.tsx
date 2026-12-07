/**
 * DerivedLine and RewireNote — fact lines under a parameter box.
 *
 * DerivedLine: a parameter the version derives from others (`derived`) is not a control;
 * its value and the rule's reason show under the box it is shown under, with a link to
 * Docs › Outputs, where the port it decides is listed.
 *
 * RewireNote: the draft stops an output that has links; the sentence names the outputs
 * and the steps whose links Save removes, with "Keep <previous value>" to undo the change.
 */

import { ArrowRightLeft, Sparkles } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface DerivedLineProps {
  /** The derived parameter's label, translated. */
  field: string;
  /** Its value as words. */
  value: string;
  /** The rule's reason, translated. */
  reason: string;
  onSeeOutputs?: () => void;
}

export function DerivedLine({ field, value, reason, onSeeOutputs }: DerivedLineProps) {
  const { t } = useI18n('workflows');
  return (
    <span data-derived="" className="flex flex-wrap items-center gap-x-2">
      <Sparkles
        className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-secondary)]"
        aria-hidden="true"
      />
      <span>{t('NODE_PANEL.DERIVED.LINE', { field, value, reason })}</span>
      {onSeeOutputs && (
        <Button
          variant="ghost"
          size="sm"
          className="h-auto px-1 py-0 text-xs"
          onPress={onSeeOutputs}
        >
          {t('NODE_PANEL.DERIVED.SEE_OUTPUTS')}
        </Button>
      )}
    </span>
  );
}

export interface RewireNoteProps {
  /** The changed parameter's label and new value, translated. */
  field: string;
  value: string;
  from: string[];
  to: string[];
  steps: string[];
  /** The value before the change, as words; Keep restores it. */
  previous: string;
  onKeep: () => void;
}

export function RewireNote({ field, value, from, to, steps, previous, onKeep }: RewireNoteProps) {
  const { t } = useI18n('workflows');
  const lead = t('NODE_PANEL.REWIRE.LEAD', { field, value });
  return (
    <span data-rewire="" className="flex flex-wrap items-start gap-x-2 text-[var(--color-text)]">
      <ArrowRightLeft className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden="true" />
      <span className="min-w-0 flex-1">
        {t('NODE_PANEL.REWIRE.SENTENCE', {
          count: steps.length,
          lead,
          from: from.join(', '),
          to: to.length ? to.join(', ') : t('NODE_PANEL.REWIRE.NONE'),
          steps: steps.join(', '),
        })}
      </span>
      <Button variant="ghost" size="sm" className="h-auto px-1 py-0 text-xs" onPress={onKeep}>
        {t('NODE_PANEL.REWIRE.KEEP', { value: previous })}
      </Button>
    </span>
  );
}
