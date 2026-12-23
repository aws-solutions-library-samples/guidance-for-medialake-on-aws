/**
 * RelatedTab — asset↔asset lineage & links.
 *
 * Derived from · Derived from this asset · Linked assets, composed from the
 * two directional relationship reads. Rows deep-link to their asset; the ⊞
 * button opens the relationship graph modal.
 */

import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { ArrowDownLeft, ArrowUpRight, Grid3x3 } from 'lucide-react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { ALL_CHIP_ID, PanelSectionToolbar } from '@/shared/components/panel';
import { useIncomingRelationships, useOutgoingRelationships } from '../../../api/relationships';
import {
  composeSections,
  humanizeRelationshipType,
  isRelatedEmpty,
  originRenditionName,
  type RelatedRow,
} from './related-model';
import { RelationshipGraphModal } from './RelationshipGraphModal';

export interface RelatedTabProps {
  assetId: string;
}

function Row({ row }: { row: RelatedRow }) {
  const { t } = useI18n(['assets']);
  const navigate = useNavigate();
  const DirectionIcon = row.direction === 'outgoing' ? ArrowUpRight : ArrowDownLeft;
  const originRendition = originRenditionName(row);
  return (
    <div className="flex flex-col border-t border-border/40 py-1.5 text-xs first:border-t-0">
      <div className="flex items-center gap-2">
        <span
          className={clsx(
            'inline-flex items-center gap-1 rounded-full border border-primary/40 bg-primary/10',
            'px-1.5 py-0.5 text-[9px] font-bold uppercase text-primary whitespace-nowrap'
          )}
          title={t(
            row.direction === 'outgoing'
              ? 'DETAIL.SHELL.RELATED.DIRECTION_OUTGOING'
              : 'DETAIL.SHELL.RELATED.DIRECTION_INCOMING'
          )}
        >
          <DirectionIcon size={9} aria-hidden="true" />
          {humanizeRelationshipType(row.type)}
        </span>
        <span className="min-w-0 flex-1 truncate text-text" title={row.otherAssetId}>
          {row.name ?? row.otherAssetId}
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={() =>
            navigate({ to: '/assets/$assetId', params: { assetId: row.otherAssetId } })
          }
          aria-label={t('DETAIL.SHELL.RELATED.OPEN_LABEL', {
            name: row.name ?? row.otherAssetId,
          })}
          className="h-6 min-w-0 px-2 text-[10px]"
        >
          {t('DETAIL.SHELL.RELATED.OPEN')}
        </Button>
      </div>
      {originRendition && (
        <span
          className="truncate pl-1 text-[10px] text-text-tertiary"
          data-testid="related-origin-rendition"
        >
          {t('DETAIL.SHELL.RELATED.ORIGIN_RENDITION', { name: originRendition })}
        </span>
      )}
    </div>
  );
}

function Section({ title, rows }: { title: string; rows: RelatedRow[] }) {
  if (rows.length === 0) return null;
  return (
    <section>
      <h4 className="mb-1 text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
        {title}
      </h4>
      <div className="rounded-lg border border-border bg-surface/60 px-2.5 py-1">
        {rows.map((row, index) => (
          <Row key={`${row.type}-${row.otherAssetId}-${index}`} row={row} />
        ))}
      </div>
    </section>
  );
}

export const RelatedTab = memo(function RelatedTab({ assetId }: RelatedTabProps) {
  const { t } = useI18n(['assets', 'common']);
  const [graphOpen, setGraphOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [section, setSection] = useState<string>(ALL_CHIP_ID);
  const { data: outgoing = [], isLoading: loadingOut } = useOutgoingRelationships(assetId);
  const {
    data: incomingPages,
    isLoading: loadingIn,
    hasNextPage,
    isFetchingNextPage,
    fetchNextPage,
  } = useIncomingRelationships(assetId);
  const incoming = useMemo(
    () => incomingPages?.pages.flatMap((page) => page.relationships) ?? [],
    [incomingPages]
  );

  const all = composeSections(assetId, outgoing, incoming);
  const loading = loadingOut || loadingIn;

  // Filter and section-narrow in one pass so the empty states below can be
  // derived from what is actually on screen rather than from the raw read.
  const sections = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const rowMatches = (row: RelatedRow) =>
      !needle ||
      (row.name ?? '').toLowerCase().includes(needle) ||
      row.otherAssetId.toLowerCase().includes(needle) ||
      row.type.toLowerCase().includes(needle);

    const pick = (id: string, rows: RelatedRow[]) =>
      section === ALL_CHIP_ID || section === id ? rows.filter(rowMatches) : [];

    return {
      derivedFrom: pick('derived-from', all.derivedFrom),
      derivedFromThis: pick('derived-from-this', all.derivedFromThis),
      linked: pick('linked', all.linked),
    };
  }, [all, query, section]);

  const filtering = query.trim() !== '' || section !== ALL_CHIP_ID;
  const empty = isRelatedEmpty(all);

  return (
    <div className="flex flex-col gap-4">
      {!loading && !empty && (
        <PanelSectionToolbar
          query={query}
          onQueryChange={setQuery}
          filterPlaceholder={t('DETAIL.SHELL.RELATED.FILTER_PLACEHOLDER')}
          // No chevrons: these sections are plain lists, not collapsible cards.
          chips={[
            { id: 'derived-from', label: t('DETAIL.SHELL.RELATED.DERIVED_FROM') },
            { id: 'derived-from-this', label: t('DETAIL.SHELL.RELATED.DERIVED_FROM_THIS') },
            { id: 'linked', label: t('DETAIL.SHELL.RELATED.LINKED') },
          ]}
          activeChip={section}
          onChipChange={setSection}
          chipGroupLabel={t('DETAIL.SHELL.RELATED.CHIP_GROUP_LABEL')}
        />
      )}

      {loading && <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
      {!loading && empty && (
        <div className="p-2" data-testid="related-empty">
          <p className="text-sm text-text-tertiary">{t('DETAIL.SHELL.RELATED.NO_RELATIONSHIPS')}</p>
          <p className="mt-1 text-[10px] text-text-tertiary">
            {t('DETAIL.SHELL.RELATED.GRAPH_START_NOTE')}
          </p>
        </div>
      )}
      {/* A filter that hides everything says so, rather than leaving a void. */}
      {!loading && !empty && isRelatedEmpty(sections) && filtering && (
        <p className="p-2 text-sm text-text-tertiary" data-testid="related-no-matches">
          {t('DETAIL.SHELL.RELATED.NO_MATCHES')}
        </p>
      )}
      {!loading && (
        <>
          <Section title={t('DETAIL.SHELL.RELATED.DERIVED_FROM')} rows={sections.derivedFrom} />
          <Section
            title={t('DETAIL.SHELL.RELATED.DERIVED_FROM_THIS')}
            rows={sections.derivedFromThis}
          />
          <Section title={t('DETAIL.SHELL.RELATED.LINKED')} rows={sections.linked} />
          {hasNextPage && (
            <Button
              variant="ghost"
              onPress={() => void fetchNextPage()}
              isDisabled={isFetchingNextPage}
              className="w-full justify-center text-xs"
              data-testid="related-load-more"
            >
              {t(isFetchingNextPage ? 'common:APP.LOADING' : 'common:ACTIONS.LOAD_MORE')}
            </Button>
          )}
        </>
      )}

      <Button
        variant="outline"
        onPress={() => setGraphOpen(true)}
        className="w-full justify-center gap-2 text-xs"
      >
        <Grid3x3 size={13} aria-hidden="true" />
        {t(
          !loading && empty
            ? 'DETAIL.SHELL.RELATED.OPEN_GRAPH_FROM_ASSET'
            : 'DETAIL.SHELL.RELATED.OPEN_GRAPH'
        )}
      </Button>

      <RelationshipGraphModal
        assetId={assetId}
        isOpen={graphOpen}
        onClose={() => setGraphOpen(false)}
      />
    </div>
  );
});
