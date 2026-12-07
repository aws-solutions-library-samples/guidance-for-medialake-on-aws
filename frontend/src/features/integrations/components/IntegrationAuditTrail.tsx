/**
 * IntegrationAuditTrail
 *
 * Renders the credential audit trail for one integration.
 *
 * `GET /integrations/{id}/audit` and the `useIntegrationAudit` hook both already
 * existed, but nothing rendered them — so the record of who read, rotated or
 * changed a credential was reachable only by calling the API by hand. That matters
 * most for `CREDENTIAL_ACCESSED` rows, which are the only visible trace of the
 * cleartext `reveal` path.
 *
 * The endpoint is cursor-paginated, so this loads pages explicitly rather than
 * rendering the first page as if it were the whole trail. On an audit surface,
 * silent truncation is worse than a visible "load more": it reads as "nothing else
 * happened".
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Badge, Button, Spinner } from '@/shared/components/ui/primitives';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import { useIntegrationAudit } from '../api';

interface AuditRecord {
  auditId?: string;
  action?: string;
  performedBy?: string;
  performedByService?: string;
  result?: string;
  timestamp?: string;
  metadata?: Record<string, unknown>;
}

function resultVariant(result?: string): BadgeVariant {
  return result === 'success' ? 'success' : result ? 'danger' : 'default';
}

export function IntegrationAuditTrail({ integrationId }: { integrationId: string }) {
  const { t } = useI18n(['integrations', 'common']);
  const { data, isLoading, error, hasNextPage, isFetchingNextPage, fetchNextPage } =
    useIntegrationAudit(integrationId);

  const records = useMemo<AuditRecord[]>(
    () => (data?.pages ?? []).flatMap((page) => (page.items as AuditRecord[]) ?? []),
    [data]
  );

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error) {
    return <div className="py-8 text-center text-danger">{t('ERRORS.AUDIT_LOAD_FAILED')}</div>;
  }

  if (records.length === 0) {
    return (
      <p className="py-8 text-center text-sm text-[var(--color-text-secondary)]">
        {t('AUDIT.EMPTY')}
      </p>
    );
  }

  return (
    <>
      <ul className="divide-y divide-[var(--color-border)]">
        {records.map((record, index) => {
          // `cleartext` marks the reveal path — worth calling out explicitly, since it
          // is the only case where a secret VALUE left the platform.
          const wasCleartext = record.metadata?.cleartext === true;
          return (
            <li
              key={record.auditId ?? `${record.timestamp}-${index}`}
              className="flex items-center justify-between gap-4 py-3"
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-[var(--color-text)]">
                    {record.action
                      ? t(`AUDIT.ACTIONS.${record.action.toUpperCase()}`, {
                          defaultValue: record.action,
                        })
                      : '—'}
                  </span>
                  {wasCleartext && <Badge variant="warning">{t('AUDIT.CLEARTEXT')}</Badge>}
                </div>
                <p className="truncate text-xs text-[var(--color-text-secondary)]">
                  {record.performedByService || record.performedBy || '—'}
                </p>
              </div>
              <div className="flex items-center gap-3 whitespace-nowrap">
                <Badge variant={resultVariant(record.result)}>
                  {record.result
                    ? t(`AUDIT.RESULTS.${record.result.toUpperCase()}`, {
                        defaultValue: record.result,
                      })
                    : '—'}
                </Badge>
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {record.timestamp ? formatDate(record.timestamp) : '—'}
                </span>
              </div>
            </li>
          );
        })}
      </ul>

      {hasNextPage && (
        <div className="flex justify-center py-3">
          <Button
            variant="ghost"
            size="sm"
            onPress={() => fetchNextPage()}
            isPending={isFetchingNextPage}
          >
            {t('AUDIT.LOAD_MORE')}
          </Button>
        </div>
      )}
    </>
  );
}
