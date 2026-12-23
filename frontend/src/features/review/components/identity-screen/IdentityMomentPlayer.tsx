/**
 * IdentityMomentPlayer — one piece of evidence, played in place.
 *
 * A reviewer deciding whether two voices or faces are one person has to hear or see the
 * moment. This mounts the asset page's own player on the identity screen, opened at the
 * evidence time, so nobody has to leave the question to check it. The player is loaded on
 * demand: a reviewer who never presses Play pays nothing for it.
 *
 * The player has single-letter shortcuts of its own, so its region is marked with
 * `OWN_KEYS_ATTRIBUTE`: while focus is inside it, the screen's decision keys stay quiet.
 */

import { lazy, Suspense } from 'react';
import { Link } from '@tanstack/react-router';
import { X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { formatTimecode } from '@/shared/utils/format';
import { OWN_KEYS_ATTRIBUTE, type PlayableMoment } from '../../utils/identity-screen';

const EmbeddedAssetPlayer = lazy(
  () => import('@/features/asset-detail/components/players/EmbeddedAssetPlayer')
);

export interface IdentityMomentPlayerProps {
  moment: PlayableMoment;
  /** The asset's title; its id when the title could not be read. */
  title: string;
  onClose: () => void;
}

export function IdentityMomentPlayer({ moment, title, onClose }: IdentityMomentPlayerProps) {
  const { t } = useI18n('review');
  const time = moment.timeMs != null ? formatTimecode(moment.timeMs) : null;
  const loading = (
    <div className="flex h-full w-full items-center justify-center" role="status">
      <Spinner size="lg" />
      <span className="sr-only">{t('IDENTITY_SCREEN.PLAYER_LOADING')}</span>
    </div>
  );

  return (
    <Surface
      variant="card"
      className="max-w-2xl space-y-2 p-3"
      role="region"
      aria-label={t('IDENTITY_SCREEN.PLAYER_LABEL', { title })}
    >
      <div className="flex items-center gap-2">
        <p className="min-w-0 flex-1 truncate text-sm font-medium text-text">
          {title}
          {time ? <span className="ml-2 tabular-nums text-text-secondary">{time}</span> : null}
        </p>
        <Link
          to="/assets/$assetId"
          params={{ assetId: moment.assetId }}
          search={moment.timeMs != null ? { t: moment.timeMs / 1000 } : {}}
          className="shrink-0 text-xs font-medium text-[var(--color-primary-text,var(--color-primary))] hover:underline"
        >
          {t('IDENTITY_SCREEN.PLAYER_OPEN_ASSET')}
        </Link>
        <Button
          size="sm"
          variant="ghost"
          isIconOnly
          onPress={onClose}
          aria-label={t('IDENTITY_SCREEN.PLAYER_CLOSE')}
        >
          <X size={16} aria-hidden="true" />
        </Button>
      </div>
      <div
        className="relative aspect-video w-full overflow-hidden rounded-lg bg-[var(--surface-bg)]"
        {...{ [OWN_KEYS_ATTRIBUTE]: '' }}
      >
        {/* A failed player must not take the question down with it. */}
        <FeatureErrorBoundary feature="IdentityMomentPlayer">
          <Suspense fallback={loading}>
            <EmbeddedAssetPlayer
              // A new moment is a new player: it opens at its own time.
              key={`${moment.assetId}-${moment.timeMs ?? 'start'}`}
              assetId={moment.assetId}
              startSeconds={moment.timeMs != null ? moment.timeMs / 1000 : undefined}
              poster={loading}
              className="absolute inset-0 h-full w-full"
            />
          </Suspense>
        </FeatureErrorBoundary>
      </div>
    </Surface>
  );
}
