/**
 * OriginalLocation — where a copied file lives in the system it was copied from.
 *
 * A record only. Media Lake does not read it, so the row has an address, a version and a
 * state, and no play, download, tier, restore or copy-bytes control. The address is
 * selectable text so a person can look the file up in the source system.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { RepresentationLocation } from '../../../types';

/** The state an Original reports: `available`, or `deleted` when the source removed it. */
function originalState(location: Pick<RepresentationLocation, 'storageStatus'>) {
  return location.storageStatus === 'deleted' ? 'deleted' : 'available';
}

export function OriginalLocation({ location }: { location: RepresentationLocation }) {
  const { t } = useI18n(['assets', 'common']);
  const state = originalState(location);
  const address = location.uri ?? location.key ?? '';

  return (
    <div
      className="flex flex-col gap-0.5 border-t border-border/40 py-1 text-[11px]"
      data-testid={`original-location-${location.locationId}`}
      data-state={state}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-full border border-border bg-surface px-1.5 py-0.5 text-[9px] font-extrabold uppercase text-text-secondary">
          {t('DETAIL.SHELL.FILES.ORIGINAL_LOCATION')}
        </span>
        <span
          className={clsx(
            'rounded-full border px-1.5 py-0.5 text-[9px] font-extrabold uppercase',
            state === 'deleted'
              ? 'border-status-warning-text/40 bg-status-warning-bg text-status-warning-text'
              : 'border-border bg-surface text-text-secondary'
          )}
          data-testid="original-location-state"
        >
          {state === 'deleted'
            ? t('DETAIL.SHELL.FILES.ORIGINAL_STATE_DELETED')
            : t('DETAIL.SHELL.FILES.ORIGINAL_STATE_AVAILABLE')}
        </span>
        <span className="text-[10px] text-text-tertiary" data-testid="original-location-note">
          {t('DETAIL.SHELL.FILES.ORIGINAL_NOT_READ')}
        </span>
      </div>
      <span
        className="min-w-0 select-all break-all font-mono text-[10px] leading-snug text-text-tertiary"
        title={t('DETAIL.SHELL.FILES.ORIGINAL_ADDRESS')}
        data-testid="original-location-address"
      >
        {address}
      </span>
      {location.objectVersionId && (
        <span className="text-[10px] text-text-tertiary" data-testid="original-location-version">
          {t('DETAIL.SHELL.FILES.ORIGINAL_VERSION', { id: location.objectVersionId })}
        </span>
      )}
    </div>
  );
}
