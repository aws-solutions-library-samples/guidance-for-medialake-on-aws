/**
 * Renders the billing quantities an invocation actually consumed.
 *
 * One "tokens" figure cannot describe this platform's work: a transcription
 * consumes no tokens and is billed per second of audio, an image job per image, a
 * rerank per query. Printing a summed token count showed `0` for all of them,
 * which reads as "this call did nothing" for work that was really charged for.
 *
 * Units that were not measured are omitted rather than shown as zero — the same
 * distinction the accounting makes, surfaced where a reader can see it.
 */

import { useI18n } from '@/i18n';
import { formatNumber } from '@/shared/utils';
import type { UsageQuantities } from '../types';
import { usageParts } from '../utils/usage';

interface UsageCellProps {
  usage: UsageQuantities | undefined;
}

export function UsageCell({ usage }: UsageCellProps) {
  // Namespaced: every key this cell renders (AI_MODELS.USAGE.UNITS.*) lives in
  // workflows.json, which is the namespace InvocationLog already loads. Without
  // it i18next resolved against the default namespace, found nothing, and
  // returned the KEY — so the usage table rendered literal
  // "AI_MODELS.USAGE.UNITS.IMAGES" text to users.
  const { t } = useI18n('workflows');
  const parts = usageParts(usage);

  if (parts.length === 0) {
    return (
      <span
        className="tabular-nums text-text-tertiary"
        title={t('AI_MODELS.USAGE.UNITS.NONE_HINT')}
      >
        {t('AI_MODELS.USAGE.UNITS.NONE')}
      </span>
    );
  }

  return (
    <span className="tabular-nums text-text">
      {parts.map((part, index) => (
        <span key={part.key}>
          {index > 0 && <span className="text-text-tertiary"> · </span>}
          {t(`AI_MODELS.USAGE.UNITS.${part.key}`, {
            value: formatNumber(part.value),
          })}
        </span>
      ))}
    </span>
  );
}
