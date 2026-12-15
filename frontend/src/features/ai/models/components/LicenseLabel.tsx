/**
 * A model's licence: its name as a link to the licence text, and a badge when the licence
 * limits commercial use. Text carries the meaning; colour is secondary.
 */

import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { LicenseInfo } from '../types';

export function LicenseLabel({ license, info }: { license: string; info?: LicenseInfo | null }) {
  const { t } = useI18n('workflows');
  if (!info) return <span>{license}</span>;
  const badge =
    info.commercialUse === 'non-commercial'
      ? { variant: 'danger' as const, key: 'NON_COMMERCIAL' }
      : info.commercialUse === 'restricted'
        ? { variant: 'warning' as const, key: 'COMMERCIAL_RESTRICTED' }
        : null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <a
        href={info.url}
        target="_blank"
        rel="noopener noreferrer"
        className="underline"
        title={t('AI_MODELS.SELF_HOSTED.LICENSE_TEXT', { license })}
      >
        {info.name}
      </a>
      {badge && (
        <Badge variant={badge.variant} title={info.note ?? undefined}>
          {t(`AI_MODELS.SELF_HOSTED.${badge.key}`)}
        </Badge>
      )}
    </span>
  );
}
