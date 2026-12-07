/**
 * VersionRetentionReadout — the version retention in force, in words.
 *
 * Says how many versions are kept and why: a connector setting, the deploy default,
 * the bucket's S3 lifecycle (with the rule that set it), an unversioned bucket, or a
 * lifecycle that expires versions by age so Media Lake keeps a count and also drops
 * what S3 removes. Also says, every time, that Media Lake never deletes S3 objects or
 * versions, because "keeping N" is easy to misread as "deleting the rest from S3".
 */

import { useI18n } from '@/i18n';
import type { EffectiveVersionRetention } from '../types';

export interface VersionRetentionReadoutProps {
  policy: EffectiveVersionRetention | null | undefined;
}

export function VersionRetentionReadout({ policy }: VersionRetentionReadoutProps) {
  const { t } = useI18n(['settings', 'common']);
  if (!policy) {
    return (
      <p className="text-xs text-text-secondary" data-testid="version-retention-readout">
        {t('CONNECTORS.VERSIONS.NOT_EVALUATED')}
      </p>
    );
  }
  const count =
    policy.maxVersions === 0
      ? t('CONNECTORS.VERSIONS.KEEP_ALL')
      : t('CONNECTORS.VERSIONS.KEEP_N', { count: policy.maxVersions });
  const reason = (() => {
    switch (policy.source) {
      case 'connector':
        return t('CONNECTORS.VERSIONS.SOURCE_CONNECTOR');
      case 's3_lifecycle':
        return t('CONNECTORS.VERSIONS.SOURCE_S3_LIFECYCLE', {
          rule: policy.s3?.ruleId || '-',
          newer: policy.s3?.newerNoncurrentVersions ?? 0,
        });
      case 's3_unversioned':
        return t('CONNECTORS.VERSIONS.SOURCE_S3_UNVERSIONED');
      case 's3_days_fallback':
        return policy.s3?.noncurrentDays
          ? t('CONNECTORS.VERSIONS.SOURCE_S3_DAYS', { days: policy.s3.noncurrentDays })
          : t('CONNECTORS.VERSIONS.SOURCE_S3_KEEPS_ALL');
      case 's3_unreadable_fallback':
        return t('CONNECTORS.VERSIONS.SOURCE_S3_UNREADABLE');
      default:
        return t('CONNECTORS.VERSIONS.SOURCE_DEPLOY_DEFAULT');
    }
  })();
  return (
    <div className="space-y-1" data-testid="version-retention-readout">
      <p className="text-sm text-text" data-testid="version-retention-count">
        {count}
      </p>
      <p className="text-xs text-text-secondary" data-testid="version-retention-reason">
        {reason}
      </p>
      <p className="text-xs text-text-tertiary">{t('CONNECTORS.VERSIONS.NEVER_DELETES_S3')}</p>
    </div>
  );
}
