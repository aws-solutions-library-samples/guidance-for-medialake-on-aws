/**
 * Provenance & activity — the entity page's side panel.
 *
 * Three tabs, Origin | Activity | Identity; the last tab is remembered. Identity (the
 * stored faces, voice and evidence bindings) exists only for a person or another identity
 * entity, and its content mounts only while that tab is selected, so its reads wait for
 * the reader to ask. A `complementary` region
 * read alongside the page (never modal): focus moves in on open and back to the
 * trigger on close, Escape closes. 480 px by default, drag-resizable 360–960 px,
 * the width remembered per browser; below 768 px it fills the screen.
 *
 * Mounted ONLY while open (`EntityActivityPanel` returns `null` when closed), so a
 * closed panel issues no read: the page-open read set stays exactly what
 * `EntityViewRoute.parallel.test.tsx` pins.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, ChevronRight, Link2, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { useAuthUser } from '@/features/auth';
import { SlidePanel } from '@/shared/components/SlidePanel';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  Switch,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  Tooltip,
  toast,
} from '@/shared/components/ui/primitives';
import { formatRelativeTime } from '@/shared/utils';
import {
  ENTITY_LIFECYCLE_ERRORS,
  errorCode,
  useEntityActivity,
  type ActivityFilters,
  type ActivityItem,
} from '../../api/lifecycle';
import {
  actorOf,
  categoryOf,
  CORE_FIELD_KEYS,
  dedupeById,
  diffSourceOf,
  groupActivity,
  isAutomated,
  mergePendingRows,
  relatedLabels,
  sentenceFor,
  type ActivityEntry,
  type ChangeCategory,
} from '../../model/activityModel';
import { useRelationshipTypes, type ContextSummary } from '../../api';
import { usePersonName } from '../../api/people';
import type { Entity } from '../../types';
import {
  MAX_WIDTH,
  MIN_WIDTH,
  TAB_STORAGE,
  WIDTH_STORAGE,
  effectiveTab,
  rememberedWidth,
  type ActivityPanelTab,
} from './panelState';

export type { ActivityPanelTab } from './panelState';
import { ActivityDiff } from './ActivityDiff';
import { useNamespaceLabel } from './useNamespaceLabel';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { OriginTab } from './OriginTab';
import { IdentityGovernancePanels } from '../IdentityGovernancePanels';
import { isIdentityEntity } from '../identity';
import { useLoadAround } from '../../api/activityLoadAround';
import { usePendingActivity } from '../../api/pendingActivity';
import { useAssetTitles } from '../../api/assetTitles';

function useIsNarrow(): boolean {
  const [narrow, setNarrow] = useState(
    () => typeof window !== 'undefined' && window.matchMedia?.('(max-width: 767px)').matches
  );
  useEffect(() => {
    const query = window.matchMedia?.('(max-width: 767px)');
    if (!query) return undefined;
    const update = () => setNarrow(query.matches);
    query.addEventListener?.('change', update);
    return () => query.removeEventListener?.('change', update);
  }, []);
  return Boolean(narrow);
}

export interface EntityActivityPanelProps {
  entityId: string;
  entity?: Entity;
  /** The page's context summary, a second source of the entity's type before `entity` answers. */
  summary?: ContextSummary;
  /** `null` → closed. */
  tab: ActivityPanelTab | null;
  /** The Activity row the URL names (`?activity=`), focused and highlighted. */
  focusedActivityId?: string | null;
  onTabChange: (tab: ActivityPanelTab) => void;
  onFocusActivity: (activityId: string | null) => void;
  onClose: () => void;
}

export function EntityActivityPanel({ tab, ...rest }: EntityActivityPanelProps) {
  if (tab === null) return null;
  return <OpenActivityPanel tab={tab} {...rest} />;
}

function OpenActivityPanel({
  entityId,
  entity,
  summary,
  tab: requestedTab,
  focusedActivityId,
  onTabChange,
  onFocusActivity,
  onClose,
}: EntityActivityPanelProps & { tab: ActivityPanelTab }) {
  const { t } = useI18n('entities');
  const hasIdentityTab = isIdentityEntity(entity, summary);
  const tab = effectiveTab(requestedTab, hasIdentityTab);
  const narrow = useIsNarrow();
  const { can } = usePermission();
  const canReadActivity = can('read', 'EntityActivity');

  return (
    <SlidePanel
      isOpen
      role="complementary"
      escapeScope="panel"
      onClose={onClose}
      title={t('ACTIVITY.PANEL_TITLE')}
      // Which entity this is about: the panel covers the page's own header.
      subtitle={entity?.name}
      initialWidth={narrow ? 4000 : rememberedWidth()}
      minWidth={narrow ? 320 : MIN_WIDTH}
      maxWidth={narrow ? 4000 : MAX_WIDTH}
      resizable={!narrow}
      onWidthChange={(width) => {
        try {
          window.localStorage.setItem(WIDTH_STORAGE, String(Math.round(width)));
        } catch {
          /* storage unavailable: the width is simply not remembered */
        }
      }}
      className={clsx(narrow && '!top-0 !right-0 !h-screen !rounded-none')}
      data-testid="entity-activity-panel"
    >
      <Tabs
        selectedKey={tab}
        onSelectionChange={(key) => {
          const next: ActivityPanelTab =
            key === 'origin' ? 'origin' : key === 'identity' ? 'identity' : 'activity';
          try {
            window.localStorage.setItem(TAB_STORAGE, next);
          } catch {
            /* not remembered */
          }
          onTabChange(next);
        }}
        className="flex min-h-0 flex-1 flex-col"
      >
        <TabList aria-label={t('ACTIVITY.PANEL_TITLE')} className="px-4">
          <Tab id="origin">{t('ACTIVITY.TAB_ORIGIN')}</Tab>
          <Tab id="activity">{t('ACTIVITY.TAB_ACTIVITY')}</Tab>
          {hasIdentityTab ? <Tab id="identity">{t('ACTIVITY.TAB_IDENTITY')}</Tab> : null}
        </TabList>
        <TabPanel id="origin" className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
          <OriginTab entity={entity} entityId={entityId} />
        </TabPanel>
        <TabPanel id="activity" className="flex min-h-0 flex-1 flex-col">
          {canReadActivity ? (
            <ActivityTab
              entityId={entityId}
              focusedActivityId={focusedActivityId ?? null}
              onFocusActivity={onFocusActivity}
            />
          ) : (
            <p className="px-4 py-6 text-sm text-text-secondary" data-testid="activity-forbidden">
              {t('ACTIVITY.FORBIDDEN')}
            </p>
          )}
        </TabPanel>
        {hasIdentityTab ? (
          // React Aria renders only the selected panel's children, so the faces, voice,
          // appearances and evidence reads start when this tab is first selected.
          <TabPanel id="identity" className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
            <IdentityGovernancePanels entityId={entityId} />
          </TabPanel>
        ) : null}
      </Tabs>
    </SlidePanel>
  );
}

// ---------------------------------------------------------------------------
// Activity
// ---------------------------------------------------------------------------

type KindFilter = 'all' | ChangeCategory;

const CATEGORY_KINDS: Record<Exclude<KindFilter, 'all'>, string[]> = {
  core: [
    'entity.created',
    'entity.updated',
    'entity.primary_asset_changed',
    'entity.trashed',
    'entity.restored',
    'entity.merged',
    'entity.absorbed',
  ],
  links: ['relationship.added', 'relationship.removed'],
  metadata: ['metadata.written', 'metadata.promoted', 'metadata.rolled_back'],
  faces: ['face.attached', 'face.removed'],
  evidence: ['evidence.attached', 'evidence.removed'],
  other: ['match_exclusion.added', 'match_exclusion.removed', 'art.set', 'art.removed'],
};

const CATEGORY_KEY: Record<ChangeCategory, string> = {
  core: 'ACTIVITY.CATEGORY_CORE',
  links: 'ACTIVITY.CATEGORY_LINKS',
  metadata: 'ACTIVITY.CATEGORY_METADATA',
  faces: 'ACTIVITY.CATEGORY_FACES',
  evidence: 'ACTIVITY.CATEGORY_EVIDENCE',
  other: 'ACTIVITY.CATEGORY_OTHER',
};

function ActivityTab({
  entityId,
  focusedActivityId,
  onFocusActivity,
}: {
  entityId: string;
  focusedActivityId: string | null;
  onFocusActivity: (id: string | null) => void;
}) {
  const { t } = useI18n('entities');
  const [peopleOnly, setPeopleOnly] = useState(false);
  const [kind, setKind] = useState<KindFilter>('all');
  const [since, setSince] = useState<'' | '1' | '7' | '30'>('');
  // The window's start, fixed when the choice is made (never computed during render).
  const [sinceFrom, setSinceFrom] = useState<string | undefined>(undefined);
  // Advanced: run and batch ids. The drafts apply on Enter or Apply, not per keystroke.
  const [runId, setRunId] = useState('');
  const [batchId, setBatchId] = useState('');
  const [runDraft, setRunDraft] = useState('');
  const [batchDraft, setBatchDraft] = useState('');
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const filters = useMemo<ActivityFilters>(() => {
    const f: ActivityFilters = {};
    if (peopleOnly) f.actorType = 'user';
    if (kind !== 'all') f.kind = CATEGORY_KINDS[kind];
    if (sinceFrom) f.from = sinceFrom;
    if (runId) f.runId = runId;
    if (batchId) f.batchId = batchId;
    return f;
  }, [peopleOnly, kind, sinceFrom, runId, batchId]);

  const query = useEntityActivity(entityId, filters);
  const pending = usePendingActivity(entityId);
  const pages = query.data?.pages ?? [];
  const pageStarts: number[] = [];
  const all: ActivityItem[] = [];
  for (const page of pages) {
    pageStarts.push(all.length);
    all.push(...page.items);
  }
  const indexed = dedupeById(all);
  // The caller's own not-yet-indexed writes sit on top, and are dropped as the projection delivers them.
  const withPending = mergePendingRows(indexed, pending, filters);
  const items = dedupeById(withPending);
  const pendingOnTop = items.length - indexed.length;
  const entries = groupActivity(
    items,
    pageStarts.slice(1).map((n) => n + pendingOnTop)
  );
  // Announce only genuinely new rows: ones that appear in the newest page after the first
  // load. Older pages ("Load older activity") extend the tail and are never announced.
  const [announcement, setAnnouncement] = useState('');
  const seenHead = useRef<Set<string> | null>(null);
  const headIds = (pages[0]?.items ?? []).map((i) => i.activityId).join('|');
  useEffect(() => {
    if (query.isFetching || query.isPending) return;
    const head = new Set(headIds ? headIds.split('|') : []);
    if (seenHead.current !== null) {
      const fresh = [...head].filter((id) => !seenHead.current?.has(id)).length;
      if (fresh > 0) setAnnouncement(t('ACTIVITY.NEW_ROWS', { count: fresh }));
    }
    seenHead.current = head;
  }, [headIds, query.isFetching, query.isPending, t]);

  const focusedVisible = focusedActivityId
    ? items.some((i) => i.activityId === focusedActivityId)
    : true;
  const focusStatus = useLoadAround({
    entityId,
    activityId: focusedActivityId,
    filters,
    found: focusedVisible,
    isPending: query.isPending,
    isError: Boolean(query.error),
    isFetchingNextPage: query.isFetchingNextPage,
    hasNextPage: Boolean(query.hasNextPage),
    pageCount: pages.length,
    fetchNextPage: query.fetchNextPage,
  });

  const error = query.error;
  const unavailable = errorCode(error) === ENTITY_LIFECYCLE_ERRORS.ACTIVITY_UNAVAILABLE;
  const applyAdvanced = () => {
    setRunId(runDraft.trim());
    setBatchId(batchDraft.trim());
  };
  const clearAdvanced = () => {
    setRunDraft('');
    setBatchDraft('');
    setRunId('');
    setBatchId('');
  };
  const filtersActive = Object.keys(filters).length > 0;
  const clearAllFilters = () => {
    setPeopleOnly(false);
    setKind('all');
    setSince('');
    setSinceFrom(undefined);
    clearAdvanced();
  };
  const filterToRun = (id: string) => {
    setRunDraft(id);
    setRunId(id);
    setAdvancedOpen(true);
  };

  const focusMessage =
    focusStatus === 'filtered'
      ? t('ACTIVITY.FOCUS_FILTERED')
      : focusStatus === 'unavailable'
        ? t('ACTIVITY.FOCUS_UNAVAILABLE')
        : focusStatus === 'too-far'
          ? t('ACTIVITY.FOCUS_TOO_FAR')
          : focusStatus === 'searching' && focusedActivityId && !query.isPending
            ? t('ACTIVITY.FOCUS_SEARCHING')
            : null;

  const kindOptions = [
    { id: 'all', label: t('ACTIVITY.FILTER_ALL') },
    ...(Object.keys(CATEGORY_KINDS) as ChangeCategory[]).map((c) => ({
      id: c,
      label: t(`ACTIVITY.FILTER_${CATEGORY_KEY[c].split('.')[1]}`),
    })),
  ];
  const sinceOptions = [
    { id: 'any', label: t('ACTIVITY.FILTER_ANY_TIME') },
    { id: '1', label: t('ACTIVITY.FILTER_LAST_DAY') },
    { id: '7', label: t('ACTIVITY.FILTER_LAST_WEEK') },
    { id: '30', label: t('ACTIVITY.FILTER_LAST_MONTH') },
  ];

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="activity-tab">
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--panel-border)] px-4 py-2 text-xs">
        <Switch isSelected={peopleOnly} onChange={setPeopleOnly} data-testid="activity-people-only">
          {t('ACTIVITY.FILTER_PEOPLE_ONLY')}
        </Switch>
        <Select
          aria-label={t('ACTIVITY.FILTER_KIND')}
          className="min-w-32 flex-none"
          items={kindOptions}
          selectedKey={kind}
          onSelectionChange={(key) => setKind((key ?? 'all') as KindFilter)}
          data-testid="activity-kind-filter"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select
          aria-label={t('ACTIVITY.FILTER_DATE')}
          className="min-w-32 flex-none"
          items={sinceOptions}
          selectedKey={since || 'any'}
          onSelectionChange={(key) => {
            const value = (key === 'any' || key === null ? '' : key) as typeof since;
            setSince(value);
            setSinceFrom(
              value ? new Date(Date.now() - Number(value) * 86_400_000).toISOString() : undefined
            );
          }}
          data-testid="activity-date-filter"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <button
          type="button"
          className="underline"
          aria-expanded={advancedOpen}
          aria-controls="activity-advanced"
          onClick={() => setAdvancedOpen((o) => !o)}
          data-testid="activity-advanced-toggle"
        >
          {t('ACTIVITY.FILTER_ADVANCED')}
        </button>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => void query.refetch()}
          aria-label={t('ACTIVITY.REFRESH')}
          data-testid="activity-refresh"
        >
          <RefreshCw
            aria-hidden="true"
            className={clsx('size-3.5', query.isFetching && 'animate-spin')}
          />
        </Button>
      </div>
      {advancedOpen ? (
        <form
          id="activity-advanced"
          className="flex flex-wrap items-end gap-3 border-b border-[var(--panel-border)] px-4 py-2 text-xs"
          onSubmit={(e) => {
            e.preventDefault();
            applyAdvanced();
          }}
          data-testid="activity-advanced"
        >
          <Input
            label={t('ACTIVITY.FILTER_RUN_ID')}
            size="sm"
            value={runDraft}
            onChange={setRunDraft}
            data-testid="activity-run-filter"
          />
          <Input
            label={t('ACTIVITY.FILTER_BATCH_ID')}
            size="sm"
            value={batchDraft}
            onChange={setBatchDraft}
            data-testid="activity-batch-filter"
          />
          <Button size="sm" variant="secondary" type="submit" data-testid="activity-advanced-apply">
            {t('ACTIVITY.FILTER_APPLY')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onPress={clearAdvanced}
            isDisabled={!runId && !batchId && !runDraft && !batchDraft}
            data-testid="activity-advanced-clear"
          >
            {t('ACTIVITY.FILTER_CLEAR')}
          </Button>
        </form>
      ) : null}

      <div aria-live="polite" className="sr-only" data-testid="activity-live">
        {announcement}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-2">
        {focusedActivityId && focusMessage && !query.isPending ? (
          <p
            className="mb-2 rounded bg-status-warning-bg px-2 py-1 text-xs text-status-warning-text"
            data-testid="activity-focus-missing"
            data-focus-status={focusStatus}
            role="status"
          >
            {focusMessage}
          </p>
        ) : null}
        {query.isPending ? (
          <Spinner size="sm" />
        ) : error ? (
          <div role="alert" className="space-y-2 py-4 text-sm" data-testid="activity-error">
            <p>{unavailable ? t('ACTIVITY.UNAVAILABLE') : t('ACTIVITY.ERROR')}</p>
            <Button size="sm" variant="secondary" onPress={() => void query.refetch()}>
              {t('ACTIVITY.RETRY')}
            </Button>
          </div>
        ) : entries.length === 0 ? (
          filtersActive ? (
            <div className="space-y-2 py-6 text-sm" data-testid="activity-empty-filtered">
              <p className="text-text-secondary">{t('ACTIVITY.EMPTY_FILTERED')}</p>
              <Button
                size="sm"
                variant="secondary"
                onPress={clearAllFilters}
                data-testid="activity-clear-filters"
              >
                {t('ACTIVITY.CLEAR_FILTERS')}
              </Button>
            </div>
          ) : (
            <p className="py-6 text-sm text-text-secondary" data-testid="activity-empty">
              {t('ACTIVITY.EMPTY')}
            </p>
          )
        ) : (
          <ul
            className="divide-y divide-[var(--surface-border)]"
            aria-label={t('ACTIVITY.TAB_ACTIVITY')}
          >
            {entries.map((entry) => (
              <EntryView
                key={entry.type === 'row' ? entry.item.activityId : entry.id}
                entry={entry}
                entityId={entityId}
                focusedActivityId={focusedActivityId}
                onFocusActivity={onFocusActivity}
                onFilterToRun={filterToRun}
              />
            ))}
          </ul>
        )}
        {query.hasNextPage ? (
          <Button
            size="sm"
            variant="ghost"
            className="mt-2"
            isDisabled={query.isFetchingNextPage}
            onPress={() => void query.fetchNextPage()}
            data-testid="activity-more"
          >
            {query.isFetchingNextPage ? <Spinner size="sm" /> : t('ACTIVITY.LOAD_MORE')}
          </Button>
        ) : null}
      </div>
    </div>
  );
}

function EntryView({
  entry,
  entityId,
  focusedActivityId,
  onFocusActivity,
  onFilterToRun,
}: {
  entry: ActivityEntry;
  entityId: string;
  focusedActivityId: string | null;
  onFocusActivity: (id: string | null) => void;
  onFilterToRun: (runId: string) => void;
}) {
  const { t } = useI18n('entities');
  const containsFocus =
    entry.type === 'group' && entry.items.some((i) => i.activityId === focusedActivityId);
  const [open, setOpen] = useState(containsFocus);
  if (entry.type === 'row') {
    return (
      <RowView
        item={entry.item}
        entityId={entityId}
        focused={entry.item.activityId === focusedActivityId}
        onFocusActivity={onFocusActivity}
      />
    );
  }
  const summary = (Object.entries(entry.counts) as [ChangeCategory, number][])
    .map(([category, count]) =>
      t('ACTIVITY.GROUP_PART', { count, what: t(CATEGORY_KEY[category]) })
    )
    .join(', ');
  const actor = entry.items[0];
  return (
    <li data-testid="activity-group" className="py-2.5">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-start gap-1.5 rounded px-1 py-0.5 text-left text-sm leading-5 hover:bg-[var(--surface-hover)]"
      >
        {open ? (
          <ChevronDown aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-text-secondary" />
        ) : (
          <ChevronRight aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-text-secondary" />
        )}
        {/* Who, then what: the same two lines a single row reads as (see `RowView`). */}
        <span className="min-w-0">
          <span className={ACTOR_LINE_CLASS}>
            <ActorName item={actor} />
          </span>{' '}
          <span className={ACTION_LINE_CLASS}>
            {t('ACTIVITY.GROUP_SUMMARY', { count: entry.items.length, summary })}
            {entry.continued ? (
              <span className="ml-1 text-text-secondary">{t('ACTIVITY.CONTINUED')}</span>
            ) : null}
          </span>
        </span>
      </button>
      {entry.runId ? (
        <Button
          size="sm"
          variant="ghost"
          className="ml-5 text-xs"
          onPress={() => onFilterToRun(entry.runId as string)}
          data-testid="activity-filter-run"
        >
          {t('ACTIVITY.FILTER_TO_RUN')}
        </Button>
      ) : null}
      {open ? (
        <ul className="ml-2.5 mt-1 divide-y divide-[var(--surface-border)] border-l border-[var(--surface-border)] pl-3">
          {entry.items.map((item) => (
            <RowView
              key={item.activityId}
              item={item}
              entityId={entityId}
              focused={item.activityId === focusedActivityId}
              onFocusActivity={onFocusActivity}
            />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

/** A relationship type's display name from the catalog, or its id while it loads. */
function useRelationshipLabel(): (id: string) => string {
  const types = useRelationshipTypes();
  return useMemo(() => {
    const byId = new Map((types.data ?? []).map((type) => [type.id, type.displayName]));
    return (id: string) => byId.get(id) || id;
  }, [types.data]);
}

function ActorName({ item }: { item: ActivityItem }) {
  const { t } = useI18n('entities');
  const me = useAuthUser()?.id;
  const resolvePerson = usePersonName();
  const actor = actorOf(item, me, resolvePerson);
  const label =
    actor.kind === 'you'
      ? t('ACTIVITY.ACTOR_YOU')
      : actor.kind === 'person'
        ? actor.name === ''
          ? t('ACTIVITY.ACTOR_FORMER_USER')
          : actor.name || t('ACTIVITY.ACTOR_PERSON')
        : actor.kind === 'pipeline'
          ? actor.step
            ? t('ACTIVITY.ACTOR_PIPELINE_STEP', { name: actor.name ?? '', step: actor.step })
            : t('ACTIVITY.ACTOR_PIPELINE', { name: actor.name ?? '' })
          : actor.kind === 'agent'
            ? t('ACTIVITY.ACTOR_AGENT', { name: actor.name ?? '' })
            : t('ACTIVITY.ACTOR_SYSTEM');
  return <strong className="font-medium">{label}</strong>;
}

/*
  How one change reads. Each row used to be a single run of text that opened with the
  actor in bold: "Pipeline Live-Hour-Interviews-Incremental · step
  materialize-entity-graph wrote Person metadata (version 3) 4 hours ago". In a list
  where most rows share one actor, that put the same two bold lines on every row and
  left the part that differs, what changed, at the end with the time wrapped under it.

  A row is two lines now. The actor is a quiet caption with the time on its right;
  the change is the line at body size and colour, starting with a capital because it
  stands on its own line. The DOM order stays actor, change, time, so a screen reader
  and `textContent` still read the sentence the i18n keys were written as.
*/
const ACTOR_LINE_CLASS = 'block min-w-0 break-words text-xs text-text-secondary';
const ACTION_LINE_CLASS = 'block min-w-0 break-words text-text first-letter:uppercase';

function RowView({
  item,
  entityId,
  focused,
  onFocusActivity,
}: {
  item: ActivityItem;
  entityId: string;
  focused: boolean;
  onFocusActivity: (id: string | null) => void;
}) {
  const { t } = useI18n('entities');
  const relationshipLabel = useRelationshipLabel();
  const labelNamespace = useNamespaceLabel();
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView?.({ block: 'center' });
  }, [focused]);

  const labels = relatedLabels(item.related);
  const assetTitles = useAssetTitles(
    labels.filter((l) => l.kind === 'asset' && !l.placeholder && !l.name).map((l) => l.id || '')
  );
  const named = labels
    .filter((l) => !l.placeholder)
    .map((l) => l.name || (l.kind === 'asset' && l.id ? assetTitles[l.id] : '') || l.id || '');
  const hidden = labels.filter((l) => l.placeholder);
  const parts = [...named];
  const hiddenEntities = hidden.filter((l) => l.kind !== 'asset').length;
  const hiddenAssets = hidden.filter((l) => l.kind === 'asset').length;
  if (hiddenEntities) parts.push(t('ACTIVITY.RESTRICTED_ENTITY', { count: hiddenEntities }));
  if (hiddenAssets) parts.push(t('ACTIVITY.RESTRICTED_ASSET', { count: hiddenAssets }));
  const sentence = sentenceFor(item, parts.join(', '));
  if (typeof sentence.values.namespace === 'string') {
    sentence.values.namespace = labelNamespace(sentence.values.namespace);
  }
  if (item.changedFields?.length) {
    sentence.values.fields = item.changedFields
      .map((f) => (CORE_FIELD_KEYS[f] ? t(CORE_FIELD_KEYS[f]) : humanizeFieldName(f)))
      .join(', ');
  }
  const relType = sentence.values.relationshipType;
  if (typeof relType === 'string') sentence.values.relationshipType = relationshipLabel(relType);
  const absolute = new Date(item.occurredAt);
  const diffSource = diffSourceOf(item);
  const [diffOpen, setDiffOpen] = useState(false);

  const copyLink = async () => {
    const url = new URL(window.location.href);
    url.searchParams.set('panel', 'activity');
    url.searchParams.set('activity', item.activityId);
    try {
      await navigator.clipboard.writeText(url.toString());
      onFocusActivity(item.activityId);
      toast.success(t('ACTIVITY.LINK_COPIED'));
    } catch {
      toast.error(t('ACTIVITY.LINK_COPY_FAILED'));
    }
  };

  return (
    <li
      ref={ref}
      data-testid="activity-row"
      data-kind={item.kind}
      data-automated={isAutomated(item) ? 'true' : 'false'}
      data-entity={entityId}
      className={clsx(
        // Two columns: the text, and the time with the copy-link control. The grid
        // places the time on the actor's line while it stays last in the DOM.
        'group grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-3 gap-y-0.5',
        'rounded px-1 py-2.5 text-sm leading-5',
        focused && 'ring-2 ring-primary',
        item.role === 'mirror' && 'text-text-secondary',
        item.pending && 'opacity-80'
      )}
      data-pending={item.pending ? 'true' : undefined}
    >
      <span className={clsx(ACTOR_LINE_CLASS, 'col-start-1 row-start-1')}>
        <ActorName item={item} />
      </span>{' '}
      <span
        className={clsx(
          ACTION_LINE_CLASS,
          'col-start-1 row-start-2',
          item.role === 'mirror' && 'text-text-secondary'
        )}
        data-testid="activity-row-action"
      >
        {t(sentence.key, sentence.values)}
        <span className="sr-only">{t(CATEGORY_KEY[categoryOf(item.kind)])}</span>
        {item.pending ? (
          <span className="ml-1 text-xs italic text-text-secondary" data-testid="activity-syncing">
            {t('ACTIVITY.SYNCING')}
          </span>
        ) : null}
        {diffSource ? (
          <>
            {' '}
            <button
              type="button"
              className="text-xs text-primary underline-offset-2 hover:underline"
              aria-expanded={diffOpen}
              onClick={() => setDiffOpen((o) => !o)}
              data-testid="activity-diff-toggle"
            >
              {diffOpen ? t('ACTIVITY.DIFF_HIDE') : t('ACTIVITY.DIFF_SHOW')}
            </button>
            {diffOpen ? (
              <div className="mt-1">
                <ActivityDiff item={item} entityId={entityId} />
              </div>
            ) : null}
          </>
        ) : null}
      </span>{' '}
      {/* The time sits on the actor's line, flush right, where the eye scans a log. */}
      <span className="col-start-2 row-start-1 justify-self-end whitespace-nowrap">
        <Tooltip
          content={`${absolute.toISOString()} UTC · ${absolute.toLocaleString(undefined, {
            timeZoneName: 'short',
          })}`}
        >
          <time
            dateTime={item.occurredAt}
            tabIndex={0}
            className="text-xs text-text-secondary outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            {formatRelativeTime(item.occurredAt)}
          </time>
        </Tooltip>
      </span>
      {/*
        Under the time, on the change's line. It is 24px (the WCAG 2.2 minimum target)
        so a control that is hidden until hover does not make every row taller.
      */}
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        className={clsx(
          'col-start-2 row-start-2 h-6 w-6 min-w-6 justify-self-end',
          'opacity-0 group-hover:opacity-100 focus-visible:opacity-100'
        )}
        aria-label={t('ACTIVITY.COPY_LINK')}
        onPress={() => void copyLink()}
      >
        <Link2 aria-hidden="true" className="size-3.5" />
      </Button>
    </li>
  );
}
