/**
 * GraphResultView — a graph search result, briefly: what matched, where, and the moments.
 *
 * Shared by the search page (two or more entities selected) and the chat (a search_graph
 * tool call). Deliberately short: one summary line, the groups as chips, the first few
 * moments as links that open the player at that time, and the step-by-step explanation
 * behind a disclosure. The full payload stays available in the chat's raw tool result.
 */
import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatTimecode, momentsOf, momentSearch, shortName, type Moment } from './format';
import type { EvidenceKind, GraphEvidence, GraphSearchResult } from './types';

/** Moments shown before the "show more" disclosure. */
export const VISIBLE_MOMENTS = 4;

const KIND_KEYS: Record<EvidenceKind, string> = {
  appearance: 'GRAPH.KIND_APPEARANCE',
  speaker: 'GRAPH.KIND_SPEAKER',
  mention: 'GRAPH.KIND_MENTION',
};

function EvidenceLine({ evidence }: { evidence: GraphEvidence[] }) {
  const { t } = useI18n(['search']);
  // One phrase per entity: its strongest kind (seen over speaking over mentioned), and the
  // entity it came through when there is one.
  const order: EvidenceKind[] = ['appearance', 'speaker', 'mention'];
  const byEntity = new Map<string, GraphEvidence>();
  for (const row of evidence) {
    const held = byEntity.get(row.entityId);
    if (!held || order.indexOf(row.kind) < order.indexOf(held.kind))
      byEntity.set(row.entityId, row);
  }
  return (
    <span className="text-[var(--color-text-secondary)]">
      {[...byEntity.values()].map((row, i) => (
        <span key={row.entityId}>
          {i > 0 ? ' · ' : ''}
          {row.name || row.entityId} {t(KIND_KEYS[row.kind])}
          {row.via?.name ? (
            <span title={row.via.name}> {t('GRAPH.VIA', { name: shortName(row.via.name) })}</span>
          ) : null}
        </span>
      ))}
    </span>
  );
}

function MomentRow({ moment }: { moment: Moment }) {
  const { t } = useI18n(['search']);
  const { segment, overlapping } = moment;
  const start = formatTimecode(segment.startMs);
  const end = formatTimecode(segment.endMs);
  const time = start && end && end !== start ? `${start}–${end}` : start;
  const asset = segment.assetTitle || segment.assetId;
  return (
    <li className="flex flex-col gap-0.5" data-testid="graph-moment">
      <Link
        to="/assets/$assetId"
        params={{ assetId: segment.assetId }}
        search={momentSearch(segment.startMs, segment.endMs)}
        className="text-[var(--color-primary)] hover:underline"
        aria-label={t('GRAPH.OPEN_MOMENT', { asset, time: start || '0:00' })}
      >
        <span className="font-medium">{asset}</span>
        {time ? <span className="ml-1.5 tabular-nums">{time}</span> : null}
      </Link>
      {overlapping > 0 ? (
        <span className="text-[var(--color-text-tertiary)]">
          {t('GRAPH.OVERLAPPING', { count: overlapping })}
        </span>
      ) : null}
      <EvidenceLine evidence={segment.evidence} />
    </li>
  );
}

export function GraphResultView({
  result,
  className,
}: {
  result: GraphSearchResult;
  className?: string;
}) {
  const { t } = useI18n(['search']);

  if (result.status === 'needs_clarification' || result.status === 'no_match') {
    return (
      <div className={clsx('text-xs', className)} data-testid="graph-result" role="status">
        {result.entities
          .filter((e) => e.status !== 'resolved')
          .map((e) => (
            <p key={e.as}>
              {e.status === 'ambiguous'
                ? t('GRAPH.AMBIGUOUS', {
                    name: e.query?.name ?? e.as,
                    candidates: (e.candidates ?? []).map((c) => c.name).join(', '),
                  })
                : t('GRAPH.NO_MATCH', { name: e.query?.name ?? e.as })}
            </p>
          ))}
      </div>
    );
  }

  const asked = result.asked ?? ['assets', 'segments'];
  const askedAssets = asked.includes('assets');
  const askedMoments = asked.includes('segments');
  // A plan with only hops answers with the entities the last hop reached.
  const reached =
    !askedAssets && !askedMoments
      ? ([...(result.sets ?? [])].reverse().find((s) => s.reachedBy?.length)?.reachedBy ?? [])
      : [];
  const moments = momentsOf(result.segments);
  const hidden = Math.max(0, moments.length - VISIBLE_MOMENTS);
  const groupsLabel = result.groups.length
    ? result.groups[0].entity.type === 'location'
      ? t('GRAPH.PLACES')
      : t('GRAPH.GROUPS', { type: result.groups[0].entity.type })
    : '';

  return (
    <div className={clsx('flex flex-col gap-1.5 text-xs', className)} data-testid="graph-result">
      <p className="font-medium text-[var(--color-text-primary)]">
        {result.status === 'no_results'
          ? t('GRAPH.NO_RESULTS')
          : reached.length
            ? t('GRAPH.REACHED', { names: reached.map((r) => r.name).join(', ') })
            : [
                askedAssets ? t('GRAPH.ASSETS', { count: result.totals.assets }) : null,
                askedMoments
                  ? t('GRAPH.MOMENTS', {
                      count: result.truncated ? result.totals.segments : moments.length,
                    })
                  : null,
              ]
                .filter(Boolean)
                .join(' · ')}
        {result.truncated ? (
          <span className="ml-1.5 font-normal text-[var(--color-text-tertiary)]">
            {t('GRAPH.TRUNCATED')}
          </span>
        ) : null}
      </p>
      {result.status === 'ok' &&
      askedMoments &&
      result.totals.assets > 0 &&
      result.totals.segments === 0 ? (
        <p className="text-[var(--color-text-secondary)]">{t('GRAPH.ASSETS_ONLY')}</p>
      ) : null}
      {result.groups.length ? (
        <div className="flex flex-wrap items-center gap-1" data-testid="graph-groups">
          <span className="text-[var(--color-text-tertiary)]">{groupsLabel}:</span>
          {result.groups.map((g) => (
            <span
              key={g.entity.id}
              className="rounded-full border border-[var(--color-border)] px-2 py-0.5"
              title={g.entity.type}
            >
              {g.entity.name}
              <span className="ml-1 text-[var(--color-text-tertiary)] tabular-nums">
                {g.level === 'segment'
                  ? moments.filter((m) => m.indexes.some((i) => g.segments.includes(i))).length
                  : g.assetCount}
              </span>
            </span>
          ))}
        </div>
      ) : null}
      {moments.length ? (
        <ul className="flex flex-col gap-1.5">
          {moments.slice(0, VISIBLE_MOMENTS).map((m, i) => (
            <MomentRow key={`${m.segment.assetId}:${m.segment.segmentId ?? i}`} moment={m} />
          ))}
        </ul>
      ) : null}
      {hidden > 0 ? (
        <details>
          <summary className="cursor-pointer text-[var(--color-text-tertiary)]">
            {t('GRAPH.MORE', { count: hidden })}
          </summary>
          <ul className="mt-1.5 flex flex-col gap-1.5">
            {moments.slice(VISIBLE_MOMENTS).map((m, i) => (
              <MomentRow key={`${m.segment.assetId}:${m.segment.segmentId ?? i}`} moment={m} />
            ))}
          </ul>
        </details>
      ) : null}
      {result.explain.length ? (
        <details>
          <summary className="cursor-pointer text-[var(--color-text-tertiary)]">
            {t('GRAPH.HOW')}
          </summary>
          <ol className="mt-1 list-decimal pl-4 text-[var(--color-text-secondary)]">
            {result.explain.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  );
}
