import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, Plus, UsersRound } from 'lucide-react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { ALL_CHIP_ID, PanelCollectionRow, PanelSectionToolbar } from '@/shared/components/panel';
import { edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import { formatTimecode } from '@/shared/utils/format';
import { useRelationshipTypes } from '@/features/entities';
import { useDetailPlayerCurrentTime } from '../../../store/detailPlayerTimeStore';
import { useAssetEntities, type AssetEntityLink } from '../../../api/entities';
import { AssetPeopleSection } from './AssetPeopleSection';
import { LinkEntityDialog } from './LinkEntityDialog';

export interface EntitiesTabProps {
  assetId: string;
  onOpenSegmentMetadata?: () => void;
  onSeek?: (seconds: number) => void;
}

function edgeRelevance(link: AssetEntityLink): string | null {
  const attrs = link.attributes ?? {};
  const relevance = attrs.relevance ?? attrs.confidence;
  return typeof relevance === 'number' ? relevance.toFixed(2) : null;
}

function relationshipLabel(id: string, displayNames: Map<string, string>): string {
  const authored = displayNames.get(id);
  if (authored?.trim()) return authored;
  const words = id
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[-_]+/g, ' ')
    .trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1).toLowerCase() : id;
}

function entityTypeLabel(type: string): string {
  const words = type
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[-_]+/g, ' ')
    .trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1).toLowerCase() : type;
}

function linkStartSeconds(link: AssetEntityLink): number | null {
  return edgeTimeToSeconds((link.attributes ?? {}).startTime);
}

function linkEndSeconds(link: AssetEntityLink): number | null {
  return edgeTimeToSeconds((link.attributes ?? {}).endTime);
}

function containsTime(link: AssetEntityLink, currentTime: number): boolean {
  const start = linkStartSeconds(link);
  if (start === null) return false;
  const end = linkEndSeconds(link);
  return end !== null && end > start
    ? currentTime >= start && currentTime < end
    : Math.abs(currentTime - start) < 1;
}

type LinkedStatus = 'active' | 'trashed' | 'gone';

/** `active` unless the API says otherwise; an unknown value must not hide a live link. */
function linkedStatusOf(link: Pick<AssetEntityLink, 'entityStatus'>): LinkedStatus {
  return link.entityStatus === 'trashed' || link.entityStatus === 'gone'
    ? link.entityStatus
    : 'active';
}

interface EntityRollup {
  entityId: string;
  status: LinkedStatus;
  entityType: string | null;
  name: string;
  links: AssetEntityLink[];
  firstStart: number | null;
  lastEnd: number | null;
  totalDuration: number;
}

/** One card per entity identity; every original edge remains reachable as an appearance. */
function rollupEntities(links: AssetEntityLink[]): EntityRollup[] {
  const byEntity = new Map<string, EntityRollup>();
  for (const link of links) {
    let row = byEntity.get(link.entityId);
    if (!row) {
      row = {
        entityId: link.entityId,
        entityType: link.entityType ?? null,
        status: 'active',
        name: link.name ?? link.entityId,
        links: [],
        firstStart: null,
        lastEnd: null,
        totalDuration: 0,
      };
      byEntity.set(link.entityId, row);
    }
    row.links.push(link);
    // One identity, one status: take the most severe any of its links reports.
    const status = linkedStatusOf(link);
    if (status === 'gone' || (status === 'trashed' && row.status === 'active')) row.status = status;
    const start = linkStartSeconds(link);
    const end = linkEndSeconds(link);
    if (start !== null)
      row.firstStart = row.firstStart === null ? start : Math.min(row.firstStart, start);
    const effectiveEnd = end !== null && start !== null && end > start ? end : start;
    if (effectiveEnd !== null)
      row.lastEnd = row.lastEnd === null ? effectiveEnd : Math.max(row.lastEnd, effectiveEnd);
    if (start !== null && end !== null && end > start) row.totalDuration += end - start;
  }

  for (const row of byEntity.values()) {
    row.links.sort((a, b) => {
      const aStart = linkStartSeconds(a);
      const bStart = linkStartSeconds(b);
      if (aStart === null && bStart === null) return 0;
      if (aStart === null) return 1;
      if (bStart === null) return -1;
      return aStart - bStart;
    });
  }

  return [...byEntity.values()].sort((a, b) => {
    if (a.firstStart !== null && b.firstStart !== null) return a.firstStart - b.firstStart;
    if (a.firstStart !== null) return -1;
    if (b.firstStart !== null) return 1;
    if (a.links.length !== b.links.length) return b.links.length - a.links.length;
    return a.name.localeCompare(b.name);
  });
}

function AppearanceTime({
  link,
  name,
  onSeek,
}: {
  link: AssetEntityLink;
  name: string;
  onSeek?: (seconds: number) => void;
}) {
  const { t } = useI18n(['assets']);
  const start = linkStartSeconds(link);
  if (start === null) return null;
  const startText = formatTimecode(start * 1000);
  const end = linkEndSeconds(link);
  const endText = end !== null && end > start ? formatTimecode(end * 1000) : null;
  const showEnd = endText !== null && endText !== startText;

  return (
    <span className="flex items-center gap-1">
      {onSeek ? (
        <button
          type="button"
          onClick={() => onSeek(start)}
          className="min-h-6 whitespace-nowrap rounded-sm font-mono text-[10px] text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          aria-label={t('DETAIL.SHELL.ENTITIES.SEEK_TO', { name, time: startText })}
          data-testid={`entity-seek-${link.relationshipId}`}
        >
          {startText}
        </button>
      ) : (
        <span className="font-mono text-[10px] text-text-tertiary">{startText}</span>
      )}
      {showEnd && (
        <>
          <span
            aria-hidden="true"
            className="whitespace-nowrap font-mono text-[10px] text-text-tertiary"
            data-testid={`entity-end-${link.relationshipId}`}
          >
            – {endText}
          </span>
          <span className="sr-only">{t('DETAIL.SHELL.ENTITIES.ENDS_AT', { time: endText })}</span>
        </>
      )}
    </span>
  );
}

function EntityRelationRow({
  row,
  currentTime,
  onSeek,
  onOpen,
}: {
  row: EntityRollup;
  currentTime: number;
  onSeek?: (seconds: number) => void;
  onOpen: () => void;
}) {
  const { t } = useI18n(['assets']);
  const active = row.links.some((link) => containsTime(link, currentTime));
  const first = row.links.find((link) => linkStartSeconds(link) !== null) ?? row.links[0];
  const firstStart = first ? linkStartSeconds(first) : null;
  const relevance = Math.max(
    ...row.links.map((link) => Number(edgeRelevance(link) ?? Number.NEGATIVE_INFINITY))
  );

  return (
    <PanelCollectionRow
      onAction={onSeek && firstStart !== null ? () => onSeek(firstStart) : undefined}
      isActive={active}
      className="flex flex-col gap-1 py-2 text-xs"
      data-testid={`entity-row-${row.entityId}`}
    >
      <div className="flex items-start gap-2">
        <span className="min-w-0 flex-1 break-words font-medium text-text" title={row.entityId}>
          {row.name}
        </span>
        {row.entityType && (
          <span className="flex-shrink-0 rounded-full border border-border bg-surface px-1.5 py-0.5 text-[9px] font-semibold text-text-secondary">
            {entityTypeLabel(row.entityType)}
          </span>
        )}
        {row.status !== 'active' && (
          <span
            className="flex-shrink-0 rounded-full border border-border bg-surface px-1.5 py-0.5 text-[9px] font-semibold text-text-secondary"
            data-testid={`entity-status-${row.entityId}`}
            data-status={row.status}
          >
            {row.status === 'trashed'
              ? t('DETAIL.SHELL.ENTITIES.IN_TRASH')
              : t('DETAIL.SHELL.ENTITIES.GONE')}
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {first && <AppearanceTime link={first} name={row.name} onSeek={onSeek} />}
        {row.links.length > 1 && (
          <span className="text-[10px] text-text-tertiary">
            {t('DETAIL.SHELL.ENTITIES.MENTION_COUNT', { count: row.links.length })}
          </span>
        )}
        {row.links.length > 1 && row.firstStart !== null && row.lastEnd !== null && (
          <span className="text-[10px] text-text-tertiary">
            {t('DETAIL.SHELL.ENTITIES.TIMING_SUMMARY', {
              first: formatTimecode(row.firstStart * 1000),
              end: formatTimecode(row.lastEnd * 1000),
              total: formatTimecode(row.totalDuration * 1000),
            })}
          </span>
        )}
        {Number.isFinite(relevance) && (
          <span className="text-[10px] text-text-tertiary">{relevance.toFixed(2)}</span>
        )}
        {/* A purged entity has no page to open; a trashed one opens read-only. */}
        {row.status !== 'gone' && (
          <Button
            variant="ghost"
            size="sm"
            onPress={onOpen}
            aria-label={t('DETAIL.SHELL.ENTITIES.OPEN_ENTITY_LABEL', { name: row.name })}
            className="ml-auto h-7 min-w-0 px-2 text-[10px]"
          >
            {t('DETAIL.SHELL.ENTITIES.OPEN')}
          </Button>
        )}
      </div>

      {row.links.length > 1 && (
        <details className="rounded-md border border-border/60 bg-surface/40 px-2 py-1">
          <summary className="flex min-h-6 cursor-pointer items-center gap-1 text-[10px] font-semibold text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm">
            <ChevronDown size={11} aria-hidden="true" />
            {t('DETAIL.SHELL.ENTITIES.APPEARANCE_DETAILS', { count: row.links.length })}
          </summary>
          <div className="mt-1 space-y-1 border-t border-border/60 pt-1">
            {row.links
              .filter((link) => link.relationshipId !== first?.relationshipId)
              .map((link) => {
                const start = linkStartSeconds(link);
                return (
                  <PanelCollectionRow
                    key={link.relationshipId}
                    onAction={onSeek && start !== null ? () => onSeek(start) : undefined}
                    isActive={containsTime(link, currentTime)}
                    withDivider={false}
                    className="flex min-h-7 items-center gap-2 rounded-sm text-[10px]"
                    data-testid={`entity-appearance-${link.relationshipId}`}
                  >
                    <AppearanceTime link={link} name={row.name} onSeek={onSeek} />
                    {edgeRelevance(link) && (
                      <span className="ml-auto text-text-tertiary">{edgeRelevance(link)}</span>
                    )}
                  </PanelCollectionRow>
                );
              })}
          </div>
        </details>
      )}
    </PanelCollectionRow>
  );
}

export const EntitiesTab = memo(function EntitiesTab({
  assetId,
  onOpenSegmentMetadata,
  onSeek,
}: EntitiesTabProps) {
  const { t } = useI18n(['assets']);
  const navigate = useNavigate();
  const currentTime = useDetailPlayerCurrentTime();
  const [linkOpen, setLinkOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [relationship, setRelationship] = useState<string>(ALL_CHIP_ID);
  const {
    groups,
    isLoading,
    isError,
    hasNextPage,
    isFetchingNextPage,
    isFetchNextPageError,
    fetchNextPage,
  } = useAssetEntities(assetId, {
    autoFetchAll: false,
  });
  const { data: relationshipTypes = [] } = useRelationshipTypes();
  const displayNames = useMemo(() => {
    const byId = new Map<string, string>();
    for (const type of relationshipTypes) {
      if (type?.id && type?.displayName) byId.set(type.id, type.displayName);
    }
    return byId;
  }, [relationshipTypes]);

  const initialLoadError = isError && !isFetchNextPageError;
  const empty = !isLoading && !initialLoadError && groups.length === 0;
  const chips = groups.map((group) => ({
    id: group.relationshipType,
    label: t('DETAIL.SHELL.ENTITIES.CHIP_COUNT', {
      label: relationshipLabel(group.relationshipType, displayNames),
      count: rollupEntities(group.links).length,
    }),
  }));

  const visibleGroups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return groups
      .filter((group) => relationship === ALL_CHIP_ID || group.relationshipType === relationship)
      .map((group) => {
        const links = needle
          ? group.links.filter(
              (link) =>
                (link.name ?? '').toLowerCase().includes(needle) ||
                link.entityId.toLowerCase().includes(needle) ||
                (link.entityType ?? '').toLowerCase().includes(needle)
            )
          : group.links;
        return { ...group, links, rows: rollupEntities(links) };
      })
      .filter((group) => group.rows.length > 0);
  }, [groups, query, relationship]);

  const filtering = query.trim() !== '' || relationship !== ALL_CHIP_ID;

  return (
    <div className="flex flex-col gap-4">
      {isLoading && <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
      {initialLoadError && (
        <p className="p-2 text-sm text-danger" data-testid="entities-error">
          {t('DETAIL.SHELL.ENTITIES.LOAD_FAILED')}
        </p>
      )}

      <AssetPeopleSection assetId={assetId} />

      {empty && (
        <div className="flex flex-col items-start gap-2 p-2" data-testid="entities-empty">
          <p className="text-sm text-text-tertiary">{t('DETAIL.SHELL.ENTITIES.NO_RELATIONS')}</p>
          <Button
            variant="primary"
            size="sm"
            onPress={() => setLinkOpen(true)}
            className="gap-1.5 text-xs"
          >
            <Plus size={12} aria-hidden="true" />
            {t('DETAIL.SHELL.ENTITIES.LINK_ENTITY')}
          </Button>
        </div>
      )}

      {!empty && !isLoading && !initialLoadError && (
        <>
          <PanelSectionToolbar
            query={query}
            onQueryChange={setQuery}
            filterPlaceholder={t('DETAIL.SHELL.ENTITIES.FILTER_PLACEHOLDER')}
            chips={chips}
            activeChip={relationship}
            onChipChange={setRelationship}
            chipGroupLabel={t('DETAIL.SHELL.ENTITIES.CHIP_GROUP_LABEL')}
          />
          {isFetchNextPageError ? (
            <div className="flex items-center gap-2 text-[10px] text-danger" role="alert">
              <span>{t('DETAIL.SHELL.ENTITIES.LOAD_FAILED')}</span>
              <button
                type="button"
                onClick={() => void fetchNextPage()}
                className="rounded-sm font-semibold underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                {t('DETAIL.SHELL.ENTITIES.RETRY')}
              </button>
            </div>
          ) : (
            (hasNextPage || isFetchingNextPage) && (
              <p className="text-[10px] text-text-tertiary" role="status">
                {t('DETAIL.SHELL.ENTITIES.LOADING_ALL')}
              </p>
            )
          )}
          {visibleGroups.length === 0 && filtering && (
            <p className="p-2 text-sm text-text-tertiary" data-testid="entities-no-matches">
              {t('DETAIL.SHELL.ENTITIES.NO_MATCHES')}
            </p>
          )}
          <section>
            <h4 className="mb-1 text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
              {t('DETAIL.SHELL.ENTITIES.ABOUT_THIS_ASSET')}
            </h4>
            <div className="flex flex-col gap-3">
              {visibleGroups.map((group) => (
                <div
                  key={group.relationshipType}
                  className="rounded-lg border border-border bg-surface/60 px-2.5 py-1"
                  data-testid={`entity-group-${group.relationshipType}`}
                >
                  <h5
                    className="flex items-center gap-1.5 pt-1 text-[10px] font-bold uppercase tracking-wider text-text-secondary"
                    data-testid={`entity-group-title-${group.relationshipType}`}
                  >
                    <span>{relationshipLabel(group.relationshipType, displayNames)}</span>
                    <span className="rounded-full bg-surface px-1.5 py-0.5 text-[9px] text-text-tertiary">
                      {t('DETAIL.SHELL.ENTITIES.GROUP_COUNT', {
                        entities: group.rows.length,
                        mentions: group.links.length,
                      })}
                    </span>
                  </h5>
                  {group.rows.map((row) => (
                    <EntityRelationRow
                      key={row.entityId}
                      row={row}
                      currentTime={currentTime}
                      onSeek={onSeek}
                      onOpen={() =>
                        navigate({
                          to: '/metadata/entities/$entityId',
                          params: { entityId: row.entityId },
                        })
                      }
                    />
                  ))}
                </div>
              ))}
            </div>
          </section>

          {onOpenSegmentMetadata && (
            <section>
              <h4 className="mb-1 text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
                {t('DETAIL.SHELL.ENTITIES.APPEARANCES')}
              </h4>
              <button
                type="button"
                onClick={onOpenSegmentMetadata}
                className={clsx(
                  'flex min-h-10 w-full items-center gap-2 rounded-lg border border-border bg-surface/60',
                  'px-2.5 py-2 text-left text-xs text-text-secondary transition-colors duration-150 hover:bg-surface',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
                data-testid="appearances-crosslink"
              >
                <UsersRound size={13} aria-hidden="true" />
                {t('DETAIL.SHELL.ENTITIES.VIEW_IN_SEGMENTS')}
              </button>
            </section>
          )}

          <Button
            variant="outline"
            onPress={() => setLinkOpen(true)}
            className="w-full justify-center gap-1.5 text-xs"
          >
            <Plus size={12} aria-hidden="true" />
            {t('DETAIL.SHELL.ENTITIES.LINK_ENTITY')}
          </Button>
        </>
      )}

      <LinkEntityDialog assetId={assetId} isOpen={linkOpen} onClose={() => setLinkOpen(false)} />
    </div>
  );
});
