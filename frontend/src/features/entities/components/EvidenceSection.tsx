/**
 * The evidence bindings on an identity.
 *
 * The modality-generic sibling of `FaceProfileSection`: one row per binding — a
 * celebrity recognition id, a voice vector address — each stating its pointer, where it
 * was seen, and **what authorised it** (a `reviewId` or a `policyRef`, the same
 * provenance contract stored faces carry). This panel is a governance surface before it
 * is a convenience one: the pointer is a lookup key, but the authorization line is why
 * the row is trustworthy.
 *
 * Faces are deliberately NOT repeated here. The face rows live in
 * `FaceProfileSection`, which owns the capacity meter, the crops and the enrollment
 * note; this panel renders generic bindings only, so the two panels never disagree
 * about the same fact.
 *
 * Modalities render generically from the pointer's own fields, ON PURPOSE: when the
 * native-diarization branch starts writing `voice` bindings, they appear here with no
 * frontend change — which is exactly the deal the reserved vocabulary bought.
 */

import { clsx } from 'clsx';
import { Fingerprint, ShieldCheck, UserCog } from 'lucide-react';
import { useAsset } from '@/features/asset-detail/api/queries';
import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils';
import { useEntityEvidence, type EvidenceBinding } from '../api';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

/**
 * What authorised this binding — same two shapes as a stored face, and the same rule:
 * a binding with neither is not supposed to exist (the repository requires one), so it
 * is surfaced as unknown rather than blanked.
 */
function authorization(binding: EvidenceBinding): {
  kind: 'review' | 'policy' | 'unknown';
  value: string;
} {
  const authorizedBy = binding.authorizedBy ?? {};
  const reviewId = typeof authorizedBy.reviewId === 'string' ? authorizedBy.reviewId : '';
  const policyRef = typeof authorizedBy.policyRef === 'string' ? authorizedBy.policyRef : '';
  if (reviewId) return { kind: 'review', value: reviewId };
  if (policyRef) return { kind: 'policy', value: policyRef };
  return { kind: 'unknown', value: '' };
}

/** One binding: modality, the pointer's own fields, source, and its authorization. */
function EvidenceRow({ binding }: { binding: EvidenceBinding }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: asset } = useAsset(binding.sourceAssetId ?? '');
  const auth = authorization(binding);
  const assetLabel = asset?.name || binding.sourceAssetId || '';
  const pointerEntries = Object.entries(binding.pointer ?? {});

  return (
    <li className={clsx(cardClass, 'flex items-start gap-3')}>
      <Fingerprint aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-text-secondary" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <Badge>{binding.modality}</Badge>
          {binding.status !== 'active' ? <Badge>{t('EVIDENCE.DEACTIVATED')}</Badge> : null}
          {assetLabel ? (
            <span className="truncate text-xs text-text-secondary">
              {t('EVIDENCE.SEEN_IN', { asset: assetLabel })}
            </span>
          ) : null}
        </div>
        {/*
          The pointer's own fields, generically. A per-modality layout would have to be
          extended for every new modality; the fields ARE the pointer's closed shape, so
          rendering them verbatim is both complete and future-proof.
        */}
        <dl className="space-y-0.5 text-xs text-text-secondary">
          {pointerEntries.map(([key, value]) => (
            <div key={key} className="flex gap-1">
              <dt className="font-medium">{key}:</dt>
              <dd className="truncate">{value}</dd>
            </div>
          ))}
        </dl>
        <p className="text-xs text-text-secondary">
          {t('EVIDENCE.ATTACHED_AT', { when: formatDateTime(binding.attachedAt) })}
        </p>
        <p className="flex items-center gap-1 text-xs text-text-secondary">
          {auth.kind === 'review' ? (
            <ShieldCheck aria-hidden className="h-3.5 w-3.5" />
          ) : (
            <UserCog aria-hidden className="h-3.5 w-3.5" />
          )}
          <span>
            {auth.kind === 'review'
              ? t('EVIDENCE.AUTHORIZED_BY_REVIEW', { value: auth.value })
              : auth.kind === 'policy'
                ? t('EVIDENCE.AUTHORIZED_BY_POLICY', { value: auth.value })
                : t('EVIDENCE.AUTHORIZED_BY_UNKNOWN')}
          </span>
        </p>
      </div>
    </li>
  );
}

export interface EvidenceSectionProps {
  entityId: string;
}

/**
 * The evidence panel for an identity.
 *
 * Renders nothing when the read fails (a deployment whose Entity Service predates the
 * route must not grow a permanent error card on every person) and nothing when the
 * identity holds no generic bindings — the face summary already has its own panel, so
 * an empty list here is noise, not a fact.
 */
export function EvidenceSection({ entityId }: EvidenceSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const { data, isError, isLoading } = useEntityEvidence(entityId);

  if (isError || isLoading) return null;

  const bindings = data?.items ?? [];
  if (bindings.length === 0) return null;

  return (
    <section className="space-y-2">
      <h2 className="text-sm font-semibold text-text">{t('EVIDENCE.TITLE')}</h2>
      <ul className="space-y-2">
        {bindings.map((binding) => (
          <EvidenceRow key={`${binding.modality}:${binding.evidenceKey}`} binding={binding} />
        ))}
      </ul>
    </section>
  );
}
