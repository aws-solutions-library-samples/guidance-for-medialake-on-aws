/**
 * Where the selected entities appear together — shown on the search page when two or more
 * entities are selected. The asset results already narrow to media linked to all of them;
 * this adds the moments where they actually co-occur and the places involved, which a
 * relevance-ranked list cannot say.
 */
import { useMemo } from 'react';
import { Users } from 'lucide-react';
import { useI18n } from '@/i18n';
import { togetherPlan, useGraphSearch } from './api';
import { GraphResultView } from './GraphResultView';

export function GraphTogetherStrip({ entityIds }: { entityIds: readonly string[] }) {
  const { t } = useI18n(['search']);
  const key = [...new Set(entityIds)].sort().join(',');
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` is the content of entityIds
  const plan = useMemo(() => togetherPlan(entityIds), [key]);
  const query = useGraphSearch(plan);
  if (!plan) return null;
  return (
    <section
      className="mx-2 sm:mx-3 md:mx-4 my-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-variant)]/40 px-3 py-2"
      aria-label={t('GRAPH.TITLE')}
      data-testid="graph-together-strip"
    >
      <h2 className="mb-1 flex items-center gap-1.5 text-xs font-semibold text-[var(--color-text-secondary)]">
        <Users className="h-3.5 w-3.5" aria-hidden />
        {t('GRAPH.TITLE')}
      </h2>
      {query.isPending ? (
        <p className="text-xs text-[var(--color-text-tertiary)]" role="status">
          {t('GRAPH.LOADING')}
        </p>
      ) : query.isError ? (
        <p className="text-xs text-[var(--color-text-tertiary)]" role="status">
          {t('GRAPH.FAILED')}
        </p>
      ) : (
        <GraphResultView result={query.data} />
      )}
    </section>
  );
}
