/**
 * RegistrationStatusCell — the connector overlay's inline registration status.
 *
 * Resolves lazily per row (only when in view / rendered): shows `checking...` while resolving,
 * then a distinct state — registered (links to the Asset) / no-op / duplicate-review / failed
 * (links to the Debug Console trace) / prefix-excluded / outside the connector / pending. Never a fake status.
 */

import { clsx } from 'clsx';
import { Chip, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useRegistrationStatus } from '../../api';
import { InAppLink } from '@/shared/components/navigation';

export interface RegistrationStatusCellProps {
  connectorId: string;
  storageUri: string;
}

const TONE: Record<string, string> = {
  registered: 'bg-status-success-bg text-status-success-text',
  no_op: 'bg-surface-variant text-text-secondary',
  duplicate_review: 'bg-status-info-bg text-status-info-text',
  failed: 'bg-status-error-bg text-status-error-text',
  prefix_excluded: 'bg-surface-variant text-text-secondary',
  outside_root: 'bg-surface-variant text-text-secondary',
  pending: 'bg-status-warning-bg text-status-warning-text',
};

export function RegistrationStatusCell({ connectorId, storageUri }: RegistrationStatusCellProps) {
  const { t } = useI18n(['settings']);
  const { data, isLoading } = useRegistrationStatus(connectorId, storageUri);

  if (isLoading || !data) {
    return (
      <span className="inline-flex items-center gap-1 text-xs text-text-tertiary">
        <Spinner size="sm" />
        {t('CONNECTORS.EXPLORER.CHECKING')}
      </span>
    );
  }

  const label = t(`CONNECTORS.EXPLORER.REG.${data.status.toUpperCase()}`, {
    defaultValue: data.status,
  });

  return (
    <div className="flex items-center gap-2">
      <Chip size="sm" className={clsx('px-2 whitespace-nowrap', TONE[data.status] ?? TONE.pending)}>
        {label}
      </Chip>
      {data.status === 'registered' && data.assetId ? (
        <InAppLink
          href={`/assets/${data.assetId}`}
          className="text-xs text-primary hover:underline"
          title={data.decision ?? ''}
        >
          {t('CONNECTORS.EXPLORER.VIEW_ASSET')}
        </InAppLink>
      ) : null}
      {data.status === 'failed' ? (
        <a
          href={`/settings/connectors/${connectorId}?tab=debug&storageUri=${encodeURIComponent(storageUri)}`}
          className="text-xs text-primary hover:underline"
        >
          {t('CONNECTORS.EXPLORER.VIEW_TRACE')}
        </a>
      ) : null}
      {data.status === 'duplicate_review' ? (
        // The quarantined object is resolved on the Duplicate Review surface —
        // without this link the state was a dead end (every sibling state links
        // somewhere; discoverability gap found on the visual pass).
        <InAppLink href="/assets/duplicate-review" className="text-xs text-primary hover:underline">
          {t('CONNECTORS.EXPLORER.REVIEW_DUPLICATE')}
        </InAppLink>
      ) : null}
    </div>
  );
}
