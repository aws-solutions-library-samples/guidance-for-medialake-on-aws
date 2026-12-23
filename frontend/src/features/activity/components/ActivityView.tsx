/**
 * ActivityView
 *
 * The tenant/platform activity stream: one page over one index, where the
 * scope (tenant vs cross-tenant) is the only difference. Renders:
 *  - tabs: Activity (default, auth decisions excluded server-side) and
 *    Authorization decisions (the authorizer's permit/deny stream),
 *  - a facet-driven filter bar (action, resource type, source, severity and
 *    actor dropdowns fed by `GET /activity/facets`, free-text search, a themed
 *    date-time range, and a platform-scope toggle shown only to holders of
 *    `platform.activity`),
 *  - humanized sentence rows (actor chip + action + resource) with severity
 *    badges (icon + label — never color-only), second-precision timestamps and
 *    per-row expand to the raw event JSON,
 *  - an async export (CSV / NDJSON) gated on `activity:export`.
 *
 * Read-only. Server-authorized: a tenant admin is auto-scoped to their own
 * tenant; a platform admin may toggle the cross-tenant view.
 */

import { useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Bot,
  ChevronDown,
  ChevronRight,
  Cog,
  Info,
  KeyRound,
  ScrollText,
  ShieldAlert,
  User,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  Badge,
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  Switch,
  Tooltip,
} from '@/config/design-system';
import { Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';
import { DateTimeRangeFields } from '@/shared/components/filters';
import { surfaceClasses } from '@/config/surface';
import { JsonView } from '@/shared/components/structured';
import { usePermission } from '@/authorization';
import {
  useActivityEvents,
  useActivityFacets,
  type ActivityEvent,
  type ActivityFacetBucket,
  type ActivityFilters,
  type ActivitySeverity,
} from '../api/activityHooks';
import { usePlatformActivity } from '../hooks/usePlatformActivity';
import { ExportDialog } from './ExportDialog';

type BadgeVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

const SEVERITY_META: Record<
  ActivitySeverity,
  { variant: BadgeVariant; icon: typeof Info; key: string }
> = {
  info: { variant: 'primary', icon: Info, key: 'INFO' },
  warning: { variant: 'warning', icon: AlertTriangle, key: 'WARNING' },
  error: { variant: 'danger', icon: AlertCircle, key: 'ERROR' },
  critical: { variant: 'danger', icon: ShieldAlert, key: 'CRITICAL' },
};

const ACTOR_TYPE_ICON: Record<string, typeof User> = {
  user: User,
  service: Cog,
  api_key: KeyRound,
  system: Bot,
};

/** Sentinel option value for "any" in the facet selects. */
const ALL = 'all';

/** The authorizer's decision stream, excluded from the default tab. */
const AUTH_DECISION_EVENT = 'AuthorizationDecision';

/** Format a timestamp with second precision — an audit trail needs ordering. */
function formatTimestampWithSeconds(iso: string, locale: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    timeStyle: 'medium',
  }).format(date);
}

/** Humanize an emitter verb (`content_reviewed` → "content reviewed"). */
function humanizeVerb(verb: string): string {
  return verb.split('_').join(' ');
}

export interface ActivityViewProps {
  /** Start with the cross-tenant (platform) scope on — used by /platform/activity. */
  defaultPlatformScope?: boolean;
}

export function ActivityView({ defaultPlatformScope = false }: ActivityViewProps) {
  const { t, currentLanguage } = useI18n(['settings', 'common']);
  const { can } = usePermission();
  const canPlatformActivity = usePlatformActivity();
  const startPlatformScoped = defaultPlatformScope && canPlatformActivity;

  const [tab, setTab] = useState<'activity' | 'authDecisions'>('activity');

  // Draft (form) filters vs. applied filters — the query only re-runs when the
  // user applies, so typing in the free-text input doesn't spam the API.
  const [severity, setSeverity] = useState<string>(ALL);
  const [actionType, setActionType] = useState<string>(ALL);
  const [resourceType, setResourceType] = useState<string>(ALL);
  const [source, setSource] = useState<string>(ALL);
  const [actorId, setActorId] = useState<string>(ALL);
  const [q, setQ] = useState('');
  const [createdAfter, setCreatedAfter] = useState('');
  const [createdBefore, setCreatedBefore] = useState('');
  const [platformScope, setPlatformScope] = useState(startPlatformScoped);

  const [appliedFilters, setAppliedFilters] = useState<ActivityFilters>(
    startPlatformScoped ? { platformScope: true } : {}
  );
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [exportOpen, setExportOpen] = useState(false);

  // The Authorization decisions tab is the same list under a fixed event-class
  // filter; everything else (filters, scope, export) applies within the tab.
  const tabFilters = useMemo<ActivityFilters>(
    () =>
      tab === 'authDecisions'
        ? { ...appliedFilters, includeAuthDecisions: true, eventType: AUTH_DECISION_EVENT }
        : appliedFilters,
    [tab, appliedFilters]
  );

  const { data, isLoading, isError, fetchNextPage, hasNextPage, isFetchingNextPage, isFetching } =
    useActivityEvents(tabFilters);
  // Facets follow the SCOPE and time range, not the narrowing filters, so the
  // dropdowns keep offering the values a different narrowing could reach.
  const facetScope = useMemo<ActivityFilters>(() => {
    const scope: ActivityFilters = {};
    if (appliedFilters.createdAfter) scope.createdAfter = appliedFilters.createdAfter;
    if (appliedFilters.createdBefore) scope.createdBefore = appliedFilters.createdBefore;
    if (appliedFilters.platformScope) scope.platformScope = true;
    if (tab === 'authDecisions') {
      scope.includeAuthDecisions = true;
      scope.eventType = AUTH_DECISION_EVENT;
    }
    return scope;
  }, [appliedFilters, tab]);
  const { data: facets } = useActivityFacets(facetScope);

  const events = useMemo(() => data?.pages.flatMap((page) => page.data.items) ?? [], [data]);

  const applyFilters = () => {
    const next: ActivityFilters = {};
    if (severity !== ALL) next.severity = severity as ActivitySeverity;
    if (actionType !== ALL) next.actionType = actionType;
    if (resourceType !== ALL) next.resourceType = resourceType;
    if (source !== ALL) next.source = source;
    if (actorId !== ALL) next.actorId = actorId;
    if (q.trim()) next.q = q.trim();
    if (createdAfter) next.createdAfter = new Date(createdAfter).toISOString();
    if (createdBefore) next.createdBefore = new Date(createdBefore).toISOString();
    if (canPlatformActivity && platformScope) next.platformScope = true;
    setExpanded(new Set());
    setAppliedFilters(next);
    logger.debug('[ActivityView] Filters applied', { filters: next });
  };

  const resetFilters = () => {
    setSeverity(ALL);
    setActionType(ALL);
    setResourceType(ALL);
    setSource(ALL);
    setActorId(ALL);
    setQ('');
    setCreatedAfter('');
    setCreatedBefore('');
    setPlatformScope(false);
    setExpanded(new Set());
    setAppliedFilters({});
  };

  const toggleRow = (eventId: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(eventId)) next.delete(eventId);
      else next.add(eventId);
      return next;
    });
  };

  const severityLabel = (value: ActivitySeverity) =>
    t(`ACTIVITY.SEVERITY_${SEVERITY_META[value].key}`);

  const facetItems = (
    buckets: ActivityFacetBucket[] | undefined,
    labelOf?: (bucket: ActivityFacetBucket) => string
  ) => [
    { id: ALL, label: t('ACTIVITY.FILTER_ANY') },
    ...(buckets ?? []).map((bucket) => ({
      id: bucket.value,
      label: `${labelOf ? labelOf(bucket) : bucket.value} (${bucket.count})`,
    })),
  ];

  const actionItems = facetItems(facets?.actionType, (b) => humanizeVerb(b.value));
  const resourceItems = facetItems(facets?.resourceType);
  const sourceItems = facetItems(facets?.source);
  const actorItems = facetItems(facets?.actorId, (b) => b.label || b.value);
  const severityItems = [
    { id: ALL, label: t('ACTIVITY.SEVERITY_ALL') },
    ...(['info', 'warning', 'error', 'critical'] as const).map((value) => ({
      id: value,
      label: severityLabel(value),
    })),
  ];

  const renderResults = () =>
    isLoading ? (
      <div className="flex items-center justify-center py-12">
        <Spinner size="lg" label={t('ACTIVITY.LOADING')} />
      </div>
    ) : isError ? (
      <p className="text-sm text-status-error-text py-8 text-center">{t('ACTIVITY.ERROR')}</p>
    ) : events.length === 0 ? (
      <div className="py-12 text-center">
        <ScrollText
          className="w-12 h-12 text-text-secondary mx-auto mb-3 opacity-50"
          aria-hidden="true"
        />
        <p className="text-text-secondary">{t('ACTIVITY.EMPTY')}</p>
      </div>
    ) : (
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-text-secondary">
              <th className="w-8 py-2" aria-hidden="true" />
              <th className="py-2 pr-4 font-medium">{t('ACTIVITY.COL_TIMESTAMP')}</th>
              <th className="py-2 pr-4 font-medium">{t('ACTIVITY.COL_ACTIVITY')}</th>
              <th className="py-2 pr-4 font-medium">{t('ACTIVITY.COL_SEVERITY')}</th>
              {appliedFilters.platformScope ? (
                <th className="py-2 pr-4 font-medium">{t('ACTIVITY.COL_TENANT')}</th>
              ) : null}
            </tr>
          </thead>
          <tbody>
            {events.map((event) => (
              <ActivityRow
                key={event.eventId}
                event={event}
                locale={currentLanguage}
                showTenant={Boolean(appliedFilters.platformScope)}
                isExpanded={expanded.has(event.eventId)}
                onToggle={() => toggleRow(event.eventId)}
                severityLabel={severityLabel}
                t={t}
              />
            ))}
          </tbody>
        </table>

        {hasNextPage && (
          <div className="flex justify-center pt-4">
            <Button
              variant="outline"
              onPress={() => void fetchNextPage()}
              isDisabled={isFetchingNextPage}
            >
              {isFetchingNextPage ? t('ACTIVITY.LOADING') : t('ACTIVITY.LOAD_MORE')}
            </Button>
          </div>
        )}
      </div>
    );

  return (
    // pb-28 keeps the last row and its load-more button clear of the floating
    // assistant prompt dock (fixed bottom-4), which otherwise occludes them.
    <div className="space-y-6 p-6 pb-28">
      {/* Header */}
      <div className="flex items-start justify-between gap-4" data-onboarding="activity-header">
        <div className="flex items-center gap-2">
          <ScrollText className="w-6 h-6 text-primary" aria-hidden="true" />
          <div>
            <h1 className="text-2xl font-bold text-text">{t('ACTIVITY.TITLE')}</h1>
            <p className="text-text-secondary mt-0.5">{t('ACTIVITY.DESC')}</p>
          </div>
        </div>
        {can('export', 'Activity') ? (
          <Button variant="outline" onPress={() => setExportOpen(true)}>
            {t('common:ACTIONS.EXPORT')}
          </Button>
        ) : null}
      </div>

      <Tabs
        selectedKey={tab}
        onSelectionChange={(key) => {
          setExpanded(new Set());
          setTab(key as 'activity' | 'authDecisions');
        }}
      >
        <TabList aria-label={t('ACTIVITY.TABS_LABEL')}>
          <Tab id="activity">{t('ACTIVITY.TAB_ACTIVITY')}</Tab>
          <Tab id="authDecisions">{t('ACTIVITY.TAB_AUTH_DECISIONS')}</Tab>
        </TabList>
        {(['activity', 'authDecisions'] as const).map((panelId) => (
          <TabPanel key={panelId} id={panelId} className="space-y-6 pt-4">
            {panelId === 'authDecisions' ? (
              <p className="text-sm text-text-secondary">{t('ACTIVITY.AUTH_DECISIONS_DESC')}</p>
            ) : null}

            {/* Filter bar */}
            <div className={`${surfaceClasses('panel')} p-4`}>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                <Input
                  label={t('ACTIVITY.FILTER_SEARCH')}
                  placeholder={t('ACTIVITY.FILTER_SEARCH_PLACEHOLDER')}
                  value={q}
                  onChange={setQ}
                />
                <Select
                  label={t('ACTIVITY.FILTER_ACTOR')}
                  items={actorItems}
                  selectedKey={actorId}
                  onSelectionChange={(key) => setActorId(String(key))}
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                <Select
                  label={t('ACTIVITY.FILTER_ACTION')}
                  items={actionItems}
                  selectedKey={actionType}
                  onSelectionChange={(key) => setActionType(String(key))}
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                <Select
                  label={t('ACTIVITY.FILTER_RESOURCE_TYPE')}
                  items={resourceItems}
                  selectedKey={resourceType}
                  onSelectionChange={(key) => setResourceType(String(key))}
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                <Select
                  label={t('ACTIVITY.FILTER_SOURCE')}
                  items={sourceItems}
                  selectedKey={source}
                  onSelectionChange={(key) => setSource(String(key))}
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                <Select
                  label={t('ACTIVITY.FILTER_SEVERITY')}
                  items={severityItems}
                  selectedKey={severity}
                  onSelectionChange={(key) => setSeverity(String(key))}
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                {/* One themed range control rather than two native fields: the native
                    calendar popup is browser chrome and cannot take app tokens. */}
                <DateTimeRangeFields
                  label={t('ACTIVITY.FILTER_CREATED_RANGE')}
                  value={{ from: createdAfter || undefined, to: createdBefore || undefined }}
                  onChange={(range) => {
                    setCreatedAfter(range.from ?? '');
                    setCreatedBefore(range.to ?? '');
                  }}
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 mt-4">
                {canPlatformActivity ? (
                  <Switch isSelected={platformScope} onChange={setPlatformScope}>
                    {t('ACTIVITY.PLATFORM_SCOPE')}
                  </Switch>
                ) : (
                  <span />
                )}
                <div className="flex items-center gap-2">
                  <Button variant="ghost" onPress={resetFilters}>
                    {t('ACTIVITY.RESET_FILTERS')}
                  </Button>
                  <Button variant="primary" onPress={applyFilters} isDisabled={isFetching}>
                    {t('ACTIVITY.APPLY_FILTERS')}
                  </Button>
                </div>
              </div>
            </div>

            {/* Results */}
            <div className={`${surfaceClasses('card')} p-4`}>{renderResults()}</div>
          </TabPanel>
        ))}
      </Tabs>

      <ExportDialog isOpen={exportOpen} onClose={() => setExportOpen(false)} filters={tabFilters} />
    </div>
  );
}

// Sub-components

interface ActivityRowProps {
  event: ActivityEvent;
  locale: string;
  showTenant: boolean;
  isExpanded: boolean;
  onToggle: () => void;
  severityLabel: (value: ActivitySeverity) => string;
  t: (key: string, options?: Record<string, unknown>) => string;
}

function ActivityRow({
  event,
  locale,
  showTenant,
  isExpanded,
  onToggle,
  severityLabel,
  t,
}: ActivityRowProps) {
  const meta = event.severity ? SEVERITY_META[event.severity] : undefined;
  const SeverityIcon = meta?.icon;
  const columns = showTenant ? 5 : 4;

  return (
    <>
      <tr className="border-b border-border align-top hover:bg-[var(--surface-bg-hover)] transition-colors">
        <td className="py-2">
          <Button
            variant="ghost"
            size="icon"
            aria-label={isExpanded ? t('ACTIVITY.COLLAPSE_DETAIL') : t('ACTIVITY.EXPAND_DETAIL')}
            aria-expanded={isExpanded}
            onPress={onToggle}
            className="w-7 h-7 min-w-7"
          >
            {isExpanded ? (
              <ChevronDown className="w-4 h-4" aria-hidden="true" />
            ) : (
              <ChevronRight className="w-4 h-4" aria-hidden="true" />
            )}
          </Button>
        </td>
        <td className="py-2 pr-4 whitespace-nowrap text-text">
          {formatTimestampWithSeconds(event.timestamp, locale)}
        </td>
        <td className="py-2 pr-4">
          <ActivitySentence event={event} t={t} />
          <div className="text-xs text-text-secondary font-mono mt-0.5">
            {event.detailType} · {event.source}
          </div>
        </td>
        <td className="py-2 pr-4">
          {meta && SeverityIcon ? (
            <Badge variant={meta.variant} className="inline-flex items-center gap-1">
              <SeverityIcon className="w-3 h-3" aria-hidden="true" />
              {severityLabel(event.severity as ActivitySeverity)}
            </Badge>
          ) : (
            <span className="text-text-secondary">—</span>
          )}
        </td>
        {showTenant ? (
          <td className="py-2 pr-4">
            <span className="font-mono text-xs text-text-secondary">{event.tenantId}</span>
          </td>
        ) : null}
      </tr>
      {isExpanded && (
        <tr className="border-b border-border">
          <td />
          <td colSpan={columns - 1} className="py-3 pr-4">
            <div className="text-xs text-text-secondary mb-1">{t('ACTIVITY.DETAIL_LABEL')}</div>
            {/* The shared tree, opened in full. Not masked: an audit record is
                shown as it was written, as it always has been here. */}
            <div
              className={`${surfaceClasses('input')} p-3 rounded-lg overflow-x-auto`}
              data-testid="activity-detail"
            >
              <JsonView
                value={event.detail}
                expandDepth="all"
                mask={false}
                ariaLabel={t('ACTIVITY.DETAIL_LABEL')}
              />
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

/**
 * The humanized row: actor chip + verb + resource. An event whose emitter
 * declared no activity block falls back to its event name.
 */
function ActivitySentence({
  event,
  t,
}: {
  event: ActivityEvent;
  t: (key: string, options?: Record<string, unknown>) => string;
}) {
  if (!event.actionType) {
    return <div className="font-medium text-text">{event.detailType}</div>;
  }
  const resource = [event.resourceType, event.resourceLabel || event.resourceId]
    .filter(Boolean)
    .join(' ');
  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-text">
      <ActorChip event={event} unknownLabel={t('ACTIVITY.ACTOR_UNKNOWN')} />
      <span>{humanizeVerb(event.actionType)}</span>
      {resource ? <span className="font-medium">{resource}</span> : null}
    </div>
  );
}

/**
 * The actor as a chip: the human label with the stable id in a tooltip, so two
 * people with the same name stay distinguishable without cluttering every row.
 */
function ActorChip({ event, unknownLabel }: { event: ActivityEvent; unknownLabel: string }) {
  if (!event.actorId) {
    return <span className="text-text-secondary">{unknownLabel}</span>;
  }
  const ActorIcon = ACTOR_TYPE_ICON[event.actorType ?? 'user'] ?? User;
  // ``{type}:{id}`` on the wire; the bare id is what a person can look up.
  const bareId = event.actorId.includes(':')
    ? event.actorId.slice(event.actorId.indexOf(':') + 1)
    : event.actorId;
  const label = event.actorLabel || bareId;
  return (
    <span className="inline-flex max-w-full items-center gap-1.5">
      <Tooltip content={<span className="font-mono text-xs">{event.actorId}</span>}>
        <Button
          variant="ghost"
          size="sm"
          className="inline-flex max-w-56 items-center gap-1 rounded-full border border-border bg-[var(--surface-bg)] px-2 py-0.5 text-xs font-medium"
        >
          <ActorIcon className="w-3 h-3 shrink-0" aria-hidden="true" />
          <span className="truncate">{label}</span>
        </Button>
      </Tooltip>
      {/* Two people can share a name: the id beside it tells them apart. */}
      {event.actorLabel ? (
        <span
          data-testid="activity-actor-id"
          className="max-w-40 truncate font-mono text-[11px] text-text-secondary"
          title={event.actorId}
        >
          {bareId}
        </span>
      ) : null}
    </span>
  );
}
