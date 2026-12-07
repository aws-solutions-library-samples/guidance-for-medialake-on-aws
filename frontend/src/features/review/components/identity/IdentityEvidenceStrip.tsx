/**
 * IdentityEvidenceStrip — where a proposal's evidence is.
 *
 * Each entry names the asset it was heard or seen in, the time when known, and the short
 * text the entities domain attached (an hour speaker id, for example). The asset links to
 * its detail page so a reviewer can watch the moment before deciding.
 */

import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import type { IdentityProposalEvidence } from '../../types/review';

function formatTime(ms: number): string {
  const total = Math.floor(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const mmss = `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
  return hours > 0 ? `${hours}:${mmss}` : mmss;
}

export function IdentityEvidenceStrip({
  evidence,
  kind,
}: {
  evidence: readonly IdentityProposalEvidence[];
  /** `face` kinds read "Seen in", every other kind "Heard in". */
  kind: string;
}) {
  const { t } = useI18n('review');
  if (evidence.length === 0) return null;
  const label = kind.startsWith('face.') ? 'IDENTITY_QUEUE.SEEN_IN' : 'IDENTITY_QUEUE.HEARD_IN';
  return (
    <div className="space-y-1">
      <p className="text-xs font-medium text-text-secondary">{t('IDENTITY_QUEUE.EVIDENCE')}</p>
      <ul className="flex flex-wrap gap-2">
        {evidence.map((entry, index) => (
          <li
            key={`${entry.assetId ?? 'none'}-${entry.timeMs ?? index}-${index}`}
            className="surface-elevated-backdrop rounded-lg px-2 py-1 text-xs text-text-primary"
          >
            {entry.assetId ? (
              <>
                {t(label)}{' '}
                <Link
                  to="/assets/$assetId"
                  params={{ assetId: entry.assetId }}
                  className="font-medium text-[var(--color-primary)] hover:underline"
                >
                  {entry.assetId}
                </Link>
              </>
            ) : null}
            {entry.timeMs != null ? (
              <span className="ml-1 tabular-nums text-text-secondary">
                {formatTime(entry.timeMs)}
              </span>
            ) : null}
            {entry.text ? <span className="ml-1 text-text-secondary">{entry.text}</span> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
