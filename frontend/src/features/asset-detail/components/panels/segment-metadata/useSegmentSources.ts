import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils';
import type { SegmentItem } from '../../../api/segments';
import { provenanceFacts } from './segment-model';

export interface SegmentSource {
  item: SegmentItem;
  facts: ReturnType<typeof provenanceFacts>;
}

/** Distinct sources across a lane's rows, first occurrence wins. */
export function useSegmentSources(
  items: readonly SegmentItem[],
  resolveUser: (id: string) => string
): SegmentSource[] {
  const { t } = useI18n(['assets']);
  const unique = new Map<string, SegmentSource>();
  for (const item of items) {
    const facts = provenanceFacts(item, {
      resolveUser,
      formatWhen: (iso) => formatDate(iso),
      actorLabel: (type) => t(`DETAIL.SHELL.SEGMENTS.ACTOR_${type.toUpperCase()}`),
    });
    if (facts.length === 0) continue;
    const key = JSON.stringify(facts.map((fact) => [fact.kind, fact.text, fact.title]));
    if (!unique.has(key)) unique.set(key, { item, facts });
  }
  return [...unique.values()];
}
