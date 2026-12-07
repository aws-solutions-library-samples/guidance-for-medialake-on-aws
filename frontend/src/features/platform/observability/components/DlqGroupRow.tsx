/**
 * DlqGroupRow — one collapsed failure signature, expandable in place.
 *
 * Forty-four `ASSET_NOT_FOUND` failures from one bad batch is one problem, so the row
 * is the group and the items are the drill-down. Two properties of the bulk actions
 * matter enough to shape the UI:
 *
 * **Eligibility is previewable before acting.** "Replay all" on a group of 44 where 32
 * are already resolved replays 12 — a fact the operator should learn from the
 * eligibility check, not from the result summary. The server has supported a dry run
 * for exactly this since the endpoint shipped; this row is its first caller.
 *
 * **A partial outcome is the expected case, not an error.** The result toast reports
 * per-outcome counts rather than collapsing them into "done", because some members
 * will always be ineligible or lose a race, and averaging that away is how an
 * operator comes to believe they replayed something they did not.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Badge, Button, Spinner, TextArea, toast } from '@/shared/components/ui/primitives';
import { BAND_STATUS_CLASSES } from '@/shared/types/health';
import { formatDateTime, formatNumber } from '@/shared/utils/format';
import { useDlqGroupAction, useDlqGroupDryRun, useDlqGroupEvents } from '../api';
import { PLATFORM_TENANT_SCOPE, type DlqGroup } from '../types';
import {
  errorCodeLabel,
  domainLabel,
  severityLabel,
  statusLabel,
  tenantLabel,
} from '../utils/labels';

/**
 * Severity → chip classes, reusing the band pairs so severity and health speak the
 * same visual language. LOW is neutral rather than green: low severity is still a
 * failure, and painting it success-coloured would say the opposite.
 */
const SEVERITY_CLASSES: Record<string, string> = {
  CRITICAL: BAND_STATUS_CLASSES.error,
  HIGH: BAND_STATUS_CLASSES.degraded,
  MEDIUM: BAND_STATUS_CLASSES.degraded,
  LOW: BAND_STATUS_CLASSES.unknown,
};

/** Matches the backend's `DiscardRequest.reason` minimum. */
const MIN_DISCARD_REASON = 3;

export interface DlqGroupRowProps {
  group: DlqGroup;
  /**
   * The inbox's active status filter, passed through to the drill-down so the
   * expanded list is the same population the group's count was computed from —
   * without it a pending-scoped row reading "44" could expand to resolved history.
   */
  statusFilter?: string;
  /** Narrows the drill-down and the group actions to one tenant, like the count. */
  tenantFilter?: string;
  onOpenEvent?: (eventId: string) => void;
}

export function DlqGroupRow({ group, statusFilter, tenantFilter, onOpenEvent }: DlqGroupRowProps) {
  const { t } = useI18n('settings');
  const [expanded, setExpanded] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [reason, setReason] = useState('');

  const action = useDlqGroupAction();
  const dryRun = useDlqGroupDryRun();

  // `enabled` gates the fetch to expansion. Without it every collapsed row issued an
  // unfiltered events query on mount — the opposite of what collapsing is for.
  // Pagination lives in the query cache, not component state: an action that
  // invalidates the inbox refetches every loaded page, so rows already on screen
  // cannot keep a stale status or reappear under a shifted page boundary.
  const events = useDlqGroupEvents(
    group.groupId,
    { status: statusFilter, tenantId: tenantFilter },
    { enabled: expanded }
  );

  const shown = events.data?.pages.flatMap((page) => page.items) ?? [];

  const run = (kind: 'replay' | 'discard') => {
    action.mutate(
      {
        groupId: group.groupId,
        action: kind,
        reason: kind === 'discard' ? reason : undefined,
        tenantId: tenantFilter,
      },
      {
        onSuccess: (result) => {
          setDiscarding(false);
          setReason('');
          // The per-item summary matters: a partial failure across a batch has to be
          // legible, not silently averaged into "done".
          toast.success(
            t('PLATFORM_OBSERVABILITY.INBOX.GROUP_DONE', {
              replayed: result.summary.replayed,
              discarded: result.summary.discarded,
              failed: result.summary.failed,
              skipped: result.summary.skipped,
            })
          );
          if (result.capped) {
            toast.error(t('PLATFORM_OBSERVABILITY.INBOX.GROUP_CAPPED'));
          }
        },
        onError: () => toast.error(t('PLATFORM_OBSERVABILITY.INBOX.ACTION_FAILED')),
      }
    );
  };

  const preview = (kind: 'replay' | 'discard') => {
    dryRun.mutate(
      {
        groupId: group.groupId,
        action: kind,
        reason: kind === 'discard' ? reason : undefined,
        tenantId: tenantFilter,
      },
      {
        onSuccess: (result) => {
          toast.success(
            t('PLATFORM_OBSERVABILITY.INBOX.DRY_RUN_RESULT', {
              eligible: result.eligible,
              matched: result.matched,
              ineligible: result.ineligible,
              action:
                kind === 'replay'
                  ? t('PLATFORM_OBSERVABILITY.INBOX.DRY_RUN_ACTION_REPLAY')
                  : t('PLATFORM_OBSERVABILITY.INBOX.DRY_RUN_ACTION_DISCARD'),
            })
          );
          if (result.capped) {
            toast.error(
              t('PLATFORM_OBSERVABILITY.INBOX.DRY_RUN_CAPPED', { count: result.matched })
            );
          }
        },
        onError: () => toast.error(t('PLATFORM_OBSERVABILITY.INBOX.ACTION_FAILED')),
      }
    );
  };

  const busy = action.isPending || dryRun.isPending;

  return (
    <li className="border-t border-surface-border">
      <div className="flex flex-wrap items-center gap-3 py-2">
        <Button
          size="sm"
          variant="ghost"
          onPress={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
        >
          {expanded ? (
            <ChevronDown aria-hidden="true" className="h-4 w-4" />
          ) : (
            <ChevronRight aria-hidden="true" className="h-4 w-4" />
          )}
          <span className="sr-only">
            {expanded
              ? t('PLATFORM_OBSERVABILITY.INBOX.COLLAPSE')
              : t('PLATFORM_OBSERVABILITY.INBOX.EXPAND')}
          </span>
        </Button>

        <span
          className={`rounded px-1.5 py-0.5 text-xs ${SEVERITY_CLASSES[group.severity] ?? BAND_STATUS_CLASSES.unknown}`}
        >
          {severityLabel(t, group.severity)}
        </span>
        {/* The friendly phrase leads; the exact code stays a hover away because an
            operator citing this failure in a search needs the literal string. */}
        <span className="text-xs font-medium text-text" title={group.errorCode}>
          {errorCodeLabel(t, group.errorCode)}
        </span>
        <span className="text-xs text-text-secondary" title={group.domain}>
          {domainLabel(t, group.domain)}
        </span>
        <Badge variant="default">
          {t('PLATFORM_OBSERVABILITY.INBOX.COUNT', { count: group.count })}
        </Badge>
        {/* The "12 of 44" number — how much of this group a replay can actually
            recover — shown up front rather than discovered from the result toast. */}
        <span className="text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.INBOX.REPLAYABLE', {
            replayable: formatNumber(group.replayableCount),
            total: formatNumber(group.count),
          })}
        </span>
        <span className="ml-auto text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.INBOX.LAST_SEEN', {
            time: formatDateTime(group.lastSeenAt),
          })}
        </span>

        {/* Replay and discard are separately grantable scopes, so they are gated
            separately — an operator may legitimately hold one and not the other. */}
        <PermissionGate action="replay" subject="PlatformObservability">
          <Button size="sm" variant="ghost" isDisabled={busy} onPress={() => preview('replay')}>
            {t('PLATFORM_OBSERVABILITY.INBOX.DRY_RUN')}
          </Button>
          <Button
            size="sm"
            variant="outline"
            isDisabled={busy || group.replayableCount === 0}
            onPress={() => run('replay')}
          >
            {t('PLATFORM_OBSERVABILITY.INBOX.REPLAY_ALL')}
          </Button>
        </PermissionGate>
        <PermissionGate action="discard" subject="PlatformObservability">
          <Button
            size="sm"
            variant="ghost"
            isDisabled={busy}
            onPress={() => setDiscarding((value) => !value)}
          >
            {t('PLATFORM_OBSERVABILITY.INBOX.DISCARD_ALL')}
          </Button>
        </PermissionGate>
      </div>

      {/* Discarding destroys the only remaining record that the work existed, so a
          reason is mandatory, recorded against every member, and the confirm button
          restates the scope — "Discard" alone does not say "up to 44 records". */}
      {discarding && (
        <div className="pb-3 pl-10">
          <TextArea
            label={t('PLATFORM_OBSERVABILITY.INBOX.DISCARD_REASON')}
            value={reason}
            onChange={setReason}
            rows={2}
            isRequired
            isInvalid={reason.length > 0 && reason.trim().length < MIN_DISCARD_REASON}
          />
          {reason.length > 0 && reason.trim().length < MIN_DISCARD_REASON && (
            <p role="alert" className="mt-1 text-xs text-danger">
              {t('PLATFORM_OBSERVABILITY.INBOX.REASON_TOO_SHORT', { min: MIN_DISCARD_REASON })}
            </p>
          )}
          <div className="mt-2 flex gap-2">
            <Button
              size="sm"
              variant="danger"
              isDisabled={reason.trim().length < MIN_DISCARD_REASON || busy}
              onPress={() => run('discard')}
            >
              {t('PLATFORM_OBSERVABILITY.INBOX.CONFIRM_DISCARD_ALL', {
                count: formatNumber(group.count),
              })}
            </Button>
            <Button size="sm" variant="ghost" onPress={() => setDiscarding(false)}>
              {t('PLATFORM_OBSERVABILITY.INBOX.CANCEL')}
            </Button>
          </div>
        </div>
      )}

      {expanded && (
        <div className="pb-3 pl-10">
          {events.isLoading ? (
            <Spinner size="sm" />
          ) : events.isError && shown.length === 0 ? (
            // A failed fetch previously fell through to "no messages in this group",
            // which asserts an empty group we never managed to read. Only shown when
            // nothing loaded: a failed *load more* keeps the pages already on screen
            // and reports below the list instead of replacing it.
            <p className="text-xs text-danger">
              {t('PLATFORM_OBSERVABILITY.INBOX.ITEMS_LOAD_FAILED')}
            </p>
          ) : shown.length > 0 ? (
            <>
              <ul className="space-y-1">
                {shown.map((event) => (
                  <li key={event.eventId} className="flex flex-wrap items-center gap-3 text-xs">
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={t('PLATFORM_OBSERVABILITY.INBOX.OPEN_MESSAGE', {
                        id: event.eventId.slice(0, 12),
                      })}
                      onPress={() => onOpenEvent?.(event.eventId)}
                    >
                      <span className="tabular-nums">{formatDateTime(event.lastSeenAt)}</span>
                    </Button>
                    <span className="text-text-secondary">{statusLabel(t, event.status)}</span>
                    {/* A group spans tenants, so each member says whose it is. */}
                    <span className="text-text-secondary">
                      {tenantLabel(t, event.tenantId, PLATFORM_TENANT_SCOPE)}
                    </span>
                    <span className="text-text-secondary">{event.queueName}</span>
                    <span className="text-text-secondary">
                      {t('PLATFORM_OBSERVABILITY.INBOX.ATTEMPTS', { count: event.attemptCount })}
                    </span>
                  </li>
                ))}
              </ul>
              {/* A group can be larger than one page. Without this, a row reading "44"
                  listed fifty at most and stopped silently. */}
              <div className="mt-2 flex items-center gap-3">
                <span className="text-xs text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.INBOX.SHOWING', {
                    shown: formatNumber(shown.length),
                    total: formatNumber(group.count),
                  })}
                </span>
                {events.hasNextPage && (
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={events.isFetchingNextPage}
                    onPress={() => events.fetchNextPage()}
                  >
                    {t('PLATFORM_OBSERVABILITY.INBOX.LOAD_MORE')}
                  </Button>
                )}
                {/* A failed load-more reported next to its control, with the loaded
                    pages intact — failing one page must not wipe the forty rows the
                    operator was reading. */}
                {events.isError && (
                  <span className="text-xs text-danger">
                    {t('PLATFORM_OBSERVABILITY.INBOX.ITEMS_LOAD_FAILED')}
                  </span>
                )}
              </div>
            </>
          ) : (
            <p className="text-xs text-text-secondary">
              {t('PLATFORM_OBSERVABILITY.INBOX.NO_ITEMS')}
            </p>
          )}
        </div>
      )}
    </li>
  );
}
