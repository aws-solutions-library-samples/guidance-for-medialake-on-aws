/**
 * AuditLogViewer
 *
 * Renders the tenant/platform audit trail: a filter bar (severity, actor,
 * event type, date range, and a platform-scope toggle shown only to holders of
 * `platform.audit`), a results table (timestamp, source/detailType, actor,
 * severity badge with icon + label — never color-only), per-row expand
 * to reveal the raw `detail` JSON, and cursor-based load-more pagination.
 *
 * Read-only. Server-authorized: a tenant admin is auto-scoped to their own
 * tenant; a platform admin may toggle the cross-tenant view.
 */

import { useContext, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Info,
  ScrollText,
  ShieldAlert,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Badge, Button, Input, Select, SelectItem, Spinner, Switch } from '@/config/design-system';
import { DateTimeRangeFields } from '@/shared/components/filters';
import { surfaceClasses } from '@/config/surface';
import { JsonView } from '@/shared/components/structured';
import { UserContext } from '@/authorization';
import { formatDateTime } from '@/features/asset-detail/utils/metadata-formatters';
import {
  useAuditEvents,
  type AuditEvent,
  type AuditEventFilters,
  type AuditSeverity,
} from '../api/auditHooks';

type BadgeVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

const SEVERITY_META: Record<
  AuditSeverity,
  { variant: BadgeVariant; icon: typeof Info; key: string }
> = {
  info: { variant: 'primary', icon: Info, key: 'INFO' },
  warning: { variant: 'warning', icon: AlertTriangle, key: 'WARNING' },
  critical: { variant: 'danger', icon: ShieldAlert, key: 'CRITICAL' },
};

/** Sentinel option value for "any severity" (Select requires a keyed item). */
const SEVERITY_ALL = 'all';
const SEVERITY_OPTIONS: Array<AuditSeverity | typeof SEVERITY_ALL> = [
  SEVERITY_ALL,
  'info',
  'warning',
  'critical',
];

/** Holders of `platform.audit` may toggle a cross-tenant view. */
function usePlatformAudit(): boolean {
  const user = useContext(UserContext);
  return useMemo(() => {
    const scopes = user?.scopes ?? [];
    return scopes.some(
      (scope) =>
        scope === 'platform.audit:list' ||
        scope === 'platform.audit:read' ||
        scope === 'platform.audit:*' ||
        scope === 'platform.*:*' ||
        scope === 'platform.*'
    );
  }, [user]);
}

export function AuditLogViewer() {
  const { t } = useI18n(['settings', 'common']);
  const canPlatformAudit = usePlatformAudit();

  // Draft (form) filters vs. applied filters — the query only re-runs when the
  // user applies, so typing in the actor/event-type inputs doesn't spam the API.
  const [severity, setSeverity] = useState<AuditSeverity | typeof SEVERITY_ALL>(SEVERITY_ALL);
  const [actor, setActor] = useState('');
  const [eventType, setEventType] = useState('');
  const [createdAfter, setCreatedAfter] = useState('');
  const [createdBefore, setCreatedBefore] = useState('');
  const [platformScope, setPlatformScope] = useState(false);

  const [appliedFilters, setAppliedFilters] = useState<AuditEventFilters>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const { data, isLoading, isError, fetchNextPage, hasNextPage, isFetchingNextPage, isFetching } =
    useAuditEvents(appliedFilters);

  const events = useMemo(() => data?.pages.flatMap((page) => page.data.items) ?? [], [data]);

  const applyFilters = () => {
    const next: AuditEventFilters = {};
    if (severity !== SEVERITY_ALL) next.severity = severity;
    if (actor.trim()) next.actor = actor.trim();
    if (eventType.trim()) next.eventType = eventType.trim();
    if (createdAfter) next.createdAfter = new Date(createdAfter).toISOString();
    if (createdBefore) next.createdBefore = new Date(createdBefore).toISOString();
    if (canPlatformAudit && platformScope) next.platformScope = true;
    setExpanded(new Set());
    setAppliedFilters(next);
    logger.debug('[AuditLogViewer] Filters applied', { filters: next });
  };

  const resetFilters = () => {
    setSeverity(SEVERITY_ALL);
    setActor('');
    setEventType('');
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

  const severityLabel = (value: AuditSeverity | typeof SEVERITY_ALL) =>
    value === SEVERITY_ALL
      ? t('AUDIT.SEVERITY_ALL')
      : t(`AUDIT.SEVERITY_${SEVERITY_META[value].key}`);

  return (
    <div className="space-y-6 p-6">
      {/* Header */}
      <div className="flex items-center gap-2" data-onboarding="audit-header">
        <ScrollText className="w-6 h-6 text-primary" aria-hidden="true" />
        <div>
          <h1 className="text-2xl font-bold text-text">{t('AUDIT.TITLE')}</h1>
          <p className="text-text-secondary mt-0.5">{t('AUDIT.DESC')}</p>
        </div>
      </div>

      {/* Filter bar */}
      <div className={`${surfaceClasses('panel')} p-4`}>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          <Select
            label={t('AUDIT.FILTER_SEVERITY')}
            items={SEVERITY_OPTIONS.map((id) => ({ id }))}
            selectedKey={severity}
            onSelectionChange={(key) => setSeverity(key as AuditSeverity | typeof SEVERITY_ALL)}
          >
            {(item: { id: AuditSeverity | typeof SEVERITY_ALL }) => (
              <SelectItem id={item.id}>{severityLabel(item.id)}</SelectItem>
            )}
          </Select>
          <Input
            label={t('AUDIT.FILTER_ACTOR')}
            placeholder={t('AUDIT.FILTER_ACTOR_PLACEHOLDER')}
            value={actor}
            onChange={setActor}
          />
          <Input
            label={t('AUDIT.FILTER_EVENT_TYPE')}
            placeholder={t('AUDIT.FILTER_EVENT_TYPE_PLACEHOLDER')}
            value={eventType}
            onChange={setEventType}
          />
          {/* One themed range control rather than two native fields. The native
              calendar popup is browser chrome and cannot take app tokens at all — see
              `DateRangePicker`. These two bounds were always one range anyway. */}
          <DateTimeRangeFields
            label={t('AUDIT.FILTER_CREATED_RANGE')}
            value={{ from: createdAfter || undefined, to: createdBefore || undefined }}
            onChange={(range) => {
              setCreatedAfter(range.from ?? '');
              setCreatedBefore(range.to ?? '');
            }}
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 mt-4">
          {canPlatformAudit ? (
            <Switch isSelected={platformScope} onChange={setPlatformScope}>
              {t('AUDIT.PLATFORM_SCOPE')}
            </Switch>
          ) : (
            <span />
          )}
          <div className="flex items-center gap-2">
            <Button variant="ghost" onPress={resetFilters}>
              {t('AUDIT.RESET_FILTERS')}
            </Button>
            <Button variant="primary" onPress={applyFilters} isDisabled={isFetching}>
              {t('AUDIT.APPLY_FILTERS')}
            </Button>
          </div>
        </div>
      </div>

      {/* Results */}
      <div className={`${surfaceClasses('card')} p-4`}>
        {isLoading ? (
          <div className="flex items-center justify-center py-12">
            <Spinner size="lg" label={t('AUDIT.LOADING')} />
          </div>
        ) : isError ? (
          <p className="text-sm text-status-error-text py-8 text-center">{t('AUDIT.ERROR')}</p>
        ) : events.length === 0 ? (
          <div className="py-12 text-center">
            <ScrollText
              className="w-12 h-12 text-text-secondary mx-auto mb-3 opacity-50"
              aria-hidden="true"
            />
            <p className="text-text-secondary">{t('AUDIT.EMPTY')}</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-text-secondary">
                  <th className="w-8 py-2" aria-hidden="true" />
                  <th className="py-2 pr-4 font-medium">{t('AUDIT.COL_TIMESTAMP')}</th>
                  <th className="py-2 pr-4 font-medium">{t('AUDIT.COL_EVENT')}</th>
                  <th className="py-2 pr-4 font-medium">{t('AUDIT.COL_ACTOR')}</th>
                  <th className="py-2 pr-4 font-medium">{t('AUDIT.COL_SEVERITY')}</th>
                </tr>
              </thead>
              <tbody>
                {events.map((event) => (
                  <AuditRow
                    key={event.eventId}
                    event={event}
                    isExpanded={expanded.has(event.eventId)}
                    onToggle={() => toggleRow(event.eventId)}
                    expandLabel={t('AUDIT.EXPAND_DETAIL')}
                    collapseLabel={t('AUDIT.COLLAPSE_DETAIL')}
                    detailLabel={t('AUDIT.DETAIL_LABEL')}
                    unknownActorLabel={t('AUDIT.ACTOR_UNKNOWN')}
                    severityLabel={severityLabel}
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
                  {isFetchingNextPage ? t('AUDIT.LOADING') : t('AUDIT.LOAD_MORE')}
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// Sub-components

interface AuditRowProps {
  event: AuditEvent;
  isExpanded: boolean;
  onToggle: () => void;
  expandLabel: string;
  collapseLabel: string;
  detailLabel: string;
  unknownActorLabel: string;
  severityLabel: (value: AuditSeverity) => string;
}

function AuditRow({
  event,
  isExpanded,
  onToggle,
  expandLabel,
  collapseLabel,
  detailLabel,
  unknownActorLabel,
  severityLabel,
}: AuditRowProps) {
  const meta = event.severity ? SEVERITY_META[event.severity] : undefined;
  const SeverityIcon = meta?.icon;

  return (
    <>
      <tr className="border-b border-border align-top hover:bg-[var(--surface-bg-hover)] transition-colors">
        <td className="py-2">
          <Button
            variant="ghost"
            size="icon"
            aria-label={isExpanded ? collapseLabel : expandLabel}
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
        <td className="py-2 pr-4 whitespace-nowrap text-text">{formatDateTime(event.timestamp)}</td>
        <td className="py-2 pr-4">
          <div className="font-medium text-text">{event.detailType}</div>
          <div className="text-xs text-text-secondary font-mono">{event.source}</div>
        </td>
        <td className="py-2 pr-4 text-text">
          {event.performedBy ? (
            <span className="font-mono text-xs">{event.performedBy}</span>
          ) : (
            <span className="text-text-secondary">{unknownActorLabel}</span>
          )}
        </td>
        <td className="py-2 pr-4">
          {meta && SeverityIcon ? (
            <Badge variant={meta.variant} className="inline-flex items-center gap-1">
              <SeverityIcon className="w-3 h-3" aria-hidden="true" />
              {severityLabel(event.severity as AuditSeverity)}
            </Badge>
          ) : (
            <span className="text-text-secondary">—</span>
          )}
        </td>
      </tr>
      {isExpanded && (
        <tr className="border-b border-border">
          <td />
          <td colSpan={4} className="py-3 pr-4">
            <div className="text-xs text-text-secondary mb-1">{detailLabel}</div>
            {/* The shared tree, opened in full. Not masked: an audit record is
                shown as it was written, as it always has been here. */}
            <div
              className={`${surfaceClasses('input')} p-3 rounded-lg overflow-x-auto`}
              data-testid="audit-detail"
            >
              <JsonView
                value={event.detail}
                expandDepth="all"
                mask={false}
                ariaLabel={detailLabel}
              />
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
