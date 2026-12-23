/**
 * AssetRetentionLine — how many versions this asset keeps, and why.
 *
 * "Keeping 10 versions (set on the connector)", or for a bucket that expires versions by
 * age, that the count is a fallback and that versions S3 expires leave the history too.
 * Read from the connector that discovered the asset (its effective retention, which the
 * Connectors API keeps current) and linked to that connector. Renders nothing for an
 * asset no connector discovered, or while the connector is loading or unreadable.
 */

import { memo } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { History } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useConnector } from '@/features/connectors/api';

const SOURCE_KEY: Record<string, string> = {
  connector: 'DETAIL.SHELL.FILES.RETENTION_CONNECTOR',
  deploy_default: 'DETAIL.SHELL.FILES.RETENTION_DEFAULT',
  s3_lifecycle: 'DETAIL.SHELL.FILES.RETENTION_S3_LIFECYCLE',
  s3_unversioned: 'DETAIL.SHELL.FILES.RETENTION_S3_UNVERSIONED',
  s3_days_fallback: 'DETAIL.SHELL.FILES.RETENTION_S3_DAYS',
  s3_unreadable_fallback: 'DETAIL.SHELL.FILES.RETENTION_S3_UNREADABLE',
};

export interface AssetRetentionLineProps {
  /** Connector that discovered the asset; absent for uploads and generated assets. */
  connectorId?: string | null;
}

export const AssetRetentionLine = memo(function AssetRetentionLine({
  connectorId,
}: AssetRetentionLineProps) {
  const { t } = useI18n(['assets']);
  const { data: connector } = useConnector(connectorId ?? undefined, {
    // A viewer or editor may not read connectors: the line is then simply not shown.
    expectedStatuses: [403],
  });
  const policy = connector?.effectiveVersionRetention;
  if (!connectorId || !connector || !policy) return null;

  const count =
    policy.maxVersions === 0
      ? t('DETAIL.SHELL.FILES.RETENTION_ALL')
      : t('DETAIL.SHELL.FILES.RETENTION_KEEPS', { count: policy.maxVersions });
  const why = t(SOURCE_KEY[policy.source] ?? 'DETAIL.SHELL.FILES.RETENTION_DEFAULT');

  return (
    <span
      className="inline-flex items-center gap-1.5 text-[11px] text-text-tertiary"
      data-testid="asset-retention-line"
    >
      <History size={11} aria-hidden="true" />
      <span>
        {count} · {why}
      </span>
      <Link
        to="/settings/connectors/$connectorId"
        params={{ connectorId }}
        className="text-primary hover:underline"
        data-testid="asset-retention-connector-link"
      >
        {connector.name}
      </Link>
    </span>
  );
});
