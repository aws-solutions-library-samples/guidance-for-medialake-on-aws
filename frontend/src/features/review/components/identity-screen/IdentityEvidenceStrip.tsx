/**
 * IdentityEvidenceStrip — where a proposal's evidence is.
 *
 * Each entry shows the crop the entities domain kept (when there is one), names the asset
 * it was heard or seen in by its title, the time when known, and the short text attached
 * (an hour speaker id, for example). The asset link opens the asset at that moment, and
 * the Play button plays it in place, so a reviewer can hear or watch the moment without
 * leaving the question.
 */

import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { useSignedMediaKey } from '@/features/asset-detail/api/playback';
import { useAssetTitles } from '@/features/entities/api/assetTitles';
import { formatTimecode } from '@/shared/utils/format';
import type { IdentityProposalEvidence } from '../../types/review';
import { PlayMomentButton, type MomentPlayback } from './PlayMomentButton';

/** The crop of one evidence entry. */
function EvidenceCrop({ cropKey }: { cropKey: string }) {
  const { data: cropUrl } = useSignedMediaKey(cropKey);
  if (!cropUrl) return null;
  /*
    No alt text describing the crop. It may show a person who is not named yet, and a
    description would put a claim about who they are into the accessibility tree. The
    entry's own text carries the facts.
  */
  return (
    <img
      src={cropUrl}
      alt=""
      className="h-10 w-10 shrink-0 rounded-md object-cover"
      loading="lazy"
    />
  );
}

export interface IdentityEvidenceStripProps extends MomentPlayback {
  evidence: readonly IdentityProposalEvidence[];
  /** `face` kinds read "Seen in", every other kind "Heard in". */
  kind: string;
  /** Whether to title the strip "Evidence"; false under a heading that already says so. */
  showHeading: boolean;
}

export function IdentityEvidenceStrip({
  evidence,
  kind,
  showHeading,
  playing,
  onPlay,
}: IdentityEvidenceStripProps) {
  const { t } = useI18n('review');
  const titles = useAssetTitles(
    evidence.flatMap((entry) => (entry.assetId ? [entry.assetId] : []))
  );
  if (evidence.length === 0) return null;
  const label = kind.startsWith('face.') ? 'IDENTITY_QUEUE.SEEN_IN' : 'IDENTITY_QUEUE.HEARD_IN';
  return (
    <div className="space-y-1">
      {showHeading ? (
        <p className="text-xs font-medium text-text-secondary">{t('IDENTITY_QUEUE.EVIDENCE')}</p>
      ) : null}
      <ul className="flex flex-wrap gap-2">
        {evidence.map((entry, index) => {
          // A failed or forbidden title read leaves the id, so the entry still says which
          // asset it was.
          const title = entry.assetId ? (titles[entry.assetId] ?? entry.assetId) : null;
          const time = entry.timeMs != null ? formatTimecode(entry.timeMs) : null;
          return (
            <li
              key={`${entry.assetId ?? 'none'}-${entry.timeMs ?? index}-${index}`}
              className="surface-elevated-backdrop flex items-center gap-2 rounded-lg px-2 py-1 text-xs text-text-primary"
            >
              {entry.cropKey ? <EvidenceCrop cropKey={entry.cropKey} /> : null}
              <span>
                {entry.assetId && title ? (
                  <>
                    {t(label)}{' '}
                    <Link
                      to="/assets/$assetId"
                      params={{ assetId: entry.assetId }}
                      search={entry.timeMs != null ? { t: entry.timeMs / 1000 } : {}}
                      aria-label={
                        time
                          ? t('IDENTITY_SCREEN.OPEN_ASSET_AT', { title, time })
                          : t('IDENTITY_SCREEN.OPEN_ASSET', { title })
                      }
                      className="font-medium text-[var(--color-primary-text,var(--color-primary))] hover:underline"
                    >
                      {title}
                    </Link>
                  </>
                ) : null}
                {time ? (
                  <span className="ml-1 tabular-nums text-text-secondary">{time}</span>
                ) : null}
                {entry.text ? <span className="ml-1 text-text-secondary">{entry.text}</span> : null}
              </span>
              {entry.assetId && title ? (
                <PlayMomentButton
                  moment={{ assetId: entry.assetId, timeMs: entry.timeMs }}
                  title={title}
                  playing={playing}
                  onPlay={onPlay}
                />
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
