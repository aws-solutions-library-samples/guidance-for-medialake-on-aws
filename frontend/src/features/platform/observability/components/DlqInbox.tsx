/**
 * DlqInbox — the failed-message inbox, grouped by default.
 *
 * Before this existed, every one of the platform's 27 dead-letter queues had zero
 * consumers: a message that exhausted its retries sat for fourteen days and then
 * expired with no record it had ever existed. This is the surface where that record
 * is now acted on.
 *
 * **Filters are server-side.** Status, severity and the free-text search all narrow
 * the query rather than the rendered page, because the scope is capped at the
 * server's bulk ceiling — filtering client-side would filter the first five hundred
 * of a forty-thousand-item backlog and present the result as the whole truth. The
 * cap itself is surfaced when hit, for the same reason.
 */

import { useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  Surface,
} from '@/shared/components/ui/primitives';
import { formatNumber } from '@/shared/utils/format';
import { useDlqGroups } from '../api';
import { DLQ_EVENT_STATUSES, DLQ_SEVERITIES } from '../types';
import { severityLabel, statusLabel } from '../utils/labels';
import { DlqEventDetail } from './DlqEventDetail';
import { DlqGroupRow } from './DlqGroupRow';

export interface DlqInboxProps {
  /** Pre-scope the inbox to one domain, when opened from a domain detail page. */
  domain?: string;
  /** Seed for the free-text search, e.g. a queue name from a deep link. */
  initialSearch?: string;
}

const ANY = '__any__';

export function DlqInbox({ domain, initialSearch }: DlqInboxProps) {
  const { t } = useI18n('settings');
  const [status, setStatus] = useState<string>('pending');
  const [severity, setSeverity] = useState<string>(ANY);
  const [search, setSearch] = useState(initialSearch ?? '');
  // Empty means every tenant: the inbox is the platform view. `PLATFORM` selects the
  // failures that carried no tenant.
  const [tenant, setTenant] = useState('');
  const [openEventId, setOpenEventId] = useState<string | null>(null);

  const filters = useMemo(() => {
    const next: Record<string, string> = {};
    if (domain) next.domain = domain;
    // "Any status" is an explicit server-side spelling, not an omitted parameter.
    // Omitting it was the previous shape, and the server defaults an absent status
    // to pending — so the filter read "Any status" while showing pending only.
    next.status = status === ANY ? 'any' : status;
    if (severity !== ANY) next.severity = severity;
    // Free text goes to the server's `search` parameter: case-insensitive substring
    // over error code OR queue name, which is what the placeholder promises. The
    // previous shape sent it as an exact-match `errorCode` filter, so typing
    // "asset" matched nothing while ASSET_NOT_FOUND failures sat in the store.
    if (search.trim()) next.search = search.trim();
    if (tenant.trim()) next.tenantId = tenant.trim();
    return next;
  }, [domain, status, severity, search, tenant]);

  /**
   * Derived from the union rather than hand-listed beside it. The previous filter
   * enumerated the four states in a separate array — the arrangement where a fifth
   * state ships and never appears in the filter. `pending` leads and is the default:
   * the other three are history, and an inbox that opens on everything ever seen
   * buries the only rows that still need a decision.
   */
  const statusOptions = useMemo(
    () => [
      ...DLQ_EVENT_STATUSES.map((value) => ({ id: value, label: statusLabel(t, value) })),
      { id: ANY, label: t('PLATFORM_OBSERVABILITY.INBOX.STATUS_ANY') },
    ],
    [t]
  );

  const severityOptions = useMemo(
    () => [
      { id: ANY, label: t('PLATFORM_OBSERVABILITY.INBOX.SEVERITY_ANY') },
      ...DLQ_SEVERITIES.map((value) => ({ id: value, label: severityLabel(t, value) })),
    ],
    [t]
  );

  const hasFilters =
    status !== 'pending' ||
    severity !== ANY ||
    search.trim().length > 0 ||
    tenant.trim().length > 0;
  const groups = useDlqGroups(filters);
  const rows = groups.data?.groups ?? [];

  return (
    <>
      <Surface variant="card">
        <Surface.Header>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-sm font-medium text-text">
                {t('PLATFORM_OBSERVABILITY.INBOX.TITLE')}
              </h3>
              <p className="mt-1 text-xs text-text-secondary">
                {t('PLATFORM_OBSERVABILITY.INBOX.DESC')}
              </p>
            </div>
            <div
              className="flex flex-wrap items-end gap-2"
              role="group"
              aria-label={t('PLATFORM_OBSERVABILITY.INBOX.FILTERS')}
            >
              <Input
                aria-label={t('PLATFORM_OBSERVABILITY.INBOX.SEARCH')}
                placeholder={t('PLATFORM_OBSERVABILITY.INBOX.SEARCH_PLACEHOLDER')}
                value={search}
                onChange={setSearch}
                size="sm"
              />
              <Input
                aria-label={t('PLATFORM_OBSERVABILITY.INBOX.TENANT')}
                placeholder={t('PLATFORM_OBSERVABILITY.INBOX.TENANT_PLACEHOLDER')}
                value={tenant}
                onChange={setTenant}
                size="sm"
              />
              <Select
                aria-label={t('PLATFORM_OBSERVABILITY.INBOX.STATUS')}
                items={statusOptions}
                selectedKey={status}
                onSelectionChange={(key) => setStatus(String(key))}
              >
                {(option) => <SelectItem id={option.id}>{option.label}</SelectItem>}
              </Select>
              <Select
                aria-label={t('PLATFORM_OBSERVABILITY.INBOX.SEVERITY')}
                items={severityOptions}
                selectedKey={severity}
                onSelectionChange={(key) => setSeverity(String(key))}
              >
                {(option) => <SelectItem id={option.id}>{option.label}</SelectItem>}
              </Select>
              {hasFilters && (
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() => {
                    setStatus('pending');
                    setSeverity(ANY);
                    setSearch('');
                    setTenant('');
                  }}
                >
                  {t('PLATFORM_OBSERVABILITY.INBOX.CLEAR_FILTERS')}
                </Button>
              )}
              {/* The inbox renders standalone on its own route, where the timeline's
                  refresh does not exist — without this, that page has no way to
                  re-ask short of a full reload. */}
              <Button
                size="sm"
                variant="outline"
                onPress={() => groups.refetch()}
                isDisabled={groups.isFetching}
                aria-label={t('PLATFORM_OBSERVABILITY.REFRESH')}
              >
                <RefreshCw
                  aria-hidden="true"
                  className={`h-4 w-4 ${groups.isFetching ? 'animate-spin' : ''}`}
                />
              </Button>
            </div>
          </div>
        </Surface.Header>

        <Surface.Body>
          {groups.isLoading ? (
            <div className="flex justify-center py-6">
              <Spinner size="sm" />
            </div>
          ) : groups.isError ? (
            <p className="py-6 text-center text-sm text-danger">
              {t('PLATFORM_OBSERVABILITY.INBOX.LOAD_FAILED')}
            </p>
          ) : rows.length === 0 ? (
            <p className="py-6 text-center text-sm text-text-secondary">
              {hasFilters
                ? t('PLATFORM_OBSERVABILITY.INBOX.NO_MATCH')
                : t('PLATFORM_OBSERVABILITY.INBOX.EMPTY')}
            </p>
          ) : (
            <>
              <p className="pb-2 text-xs text-text-secondary">
                {t('PLATFORM_OBSERVABILITY.INBOX.SUMMARY', {
                  count: rows.length,
                  messages: formatNumber(groups.data?.totalItems ?? 0),
                })}
              </p>
              {/* The server truncated the scope, so the totals above are a floor. An
                  operator acting on "everything" needs to know they were shown the
                  first slice of it. */}
              {groups.data?.capped && (
                <p className="mb-2 rounded-md bg-status-warning-bg px-3 py-2 text-xs text-status-warning-text">
                  {t('PLATFORM_OBSERVABILITY.INBOX.SCOPE_CAPPED', {
                    count: formatNumber(groups.data.totalItems),
                  })}
                </p>
              )}
              <ul>
                {rows.map((group) => (
                  <DlqGroupRow
                    key={group.groupId}
                    group={group}
                    // The drill-down inherits the status filter, so expanding a
                    // group lists the same population its count was computed from.
                    statusFilter={filters.status}
                    tenantFilter={filters.tenantId}
                    onOpenEvent={setOpenEventId}
                  />
                ))}
              </ul>
            </>
          )}
        </Surface.Body>
      </Surface>

      <DlqEventDetail eventId={openEventId} onClose={() => setOpenEventId(null)} />
    </>
  );
}
