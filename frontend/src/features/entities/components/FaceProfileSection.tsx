/**
 * The face templates stored for an identity.
 *
 * This panel is a governance surface before it is a convenience one. Every row is a stored
 * biometric, and what matters about each is not the picture but the four facts beside it:
 * which asset and moment it came from, when it was indexed, which face model version
 * produced it, and **what authorised it** — a `reviewId` (a person decided) or a
 * `policyRef` (an unattended run did, under a named policy). That provenance is required
 * on every attachment, so it is rendered rather than tucked into a tooltip.
 *
 * **The panel is shown even when the deployment stores nothing.** `faces.enrollment_enabled`
 * off means no new vector can be attached, but it does not mean none exists — a deployment
 * that turned it off keeps whatever it stored before, and that set is exactly what an
 * erasure has to clear. Hiding the panel in that state would hide the thing somebody
 * turning the flag off most needs to see. The read route is deliberately not gated on the
 * flag for the same reason.
 *
 * Crops are signed per row through the media plane. A crop whose retention window has
 * passed renders as an absent image rather than an error: the retention rules exist to remove them,
 * so their absence is the system working.
 *
 * Person-faces T3.6 adds, from `GET entities/{id}/faces/appearances`: each stored face's
 * source (a name card, a reviewer, an unattended run, a matching voice), the recurring
 * (global) faces bound to the person with their number, "Seen in" (the live hours and assets
 * those faces and the stored faces came from, paged), the tenant's face mode when it is not
 * `persistent`, and "Remove face data" behind a confirmation.
 */

import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { ScanFace, ShieldCheck, UserCog } from 'lucide-react';
import { useEntityFacePermissions, usePermission } from '@/authorization';
import { useSignedMediaKey } from '@/features/asset-detail/api/playback';
import { useAsset } from '@/features/asset-detail/api/queries';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import { Badge, Button, toast } from '@/shared/components/ui/primitives';
import { formatDateTime, formatDuration } from '@/shared/utils';
import {
  useEntityFaces,
  useFaceAppearances,
  useFaceCollection,
  useRemoveFaceEvidence,
  type IdentityFace,
  type PersonFaceAppearance,
  type PersonFaceCluster,
} from '../api';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

/**
 * What authorised this attachment, as a label plus whether a machine decided it.
 *
 * Two shapes, and the difference is the whole point: a review id means a person named the
 * person, a policy ref means a machine did under a policy somebody signed off. An
 * attachment with neither is not supposed to exist — the repository requires one — so it is
 * surfaced as unknown rather than blank, because a stored biometric with no recorded
 * authority is the one case worth noticing.
 */
function authorization(face: IdentityFace): {
  kind: 'review' | 'policy' | 'unknown';
  value: string;
} {
  const authorizedBy = face.authorizedBy ?? {};
  const reviewId = typeof authorizedBy.reviewId === 'string' ? authorizedBy.reviewId : '';
  const policyRef = typeof authorizedBy.policyRef === 'string' ? authorizedBy.policyRef : '';
  if (reviewId) return { kind: 'review', value: reviewId };
  if (policyRef) return { kind: 'policy', value: policyRef };
  return { kind: 'unknown', value: '' };
}

/** Where a stored face came from, as a short label. Literal keys per branch. */
function SourceBadge({ source }: { source: string | undefined }) {
  const { t } = useI18n(['entities']);
  if (!source) return null;
  const label =
    source === 'card'
      ? t('FACE_PROFILE.SOURCE.CARD')
      : source === 'review'
        ? t('FACE_PROFILE.SOURCE.REVIEW')
        : source === 'voice'
          ? t('FACE_PROFILE.SOURCE.VOICE')
          : t('FACE_PROFILE.SOURCE.UNATTENDED');
  return <Badge variant="default">{label}</Badge>;
}

/** One stored face: its crop, where it came from, and what authorised storing it. */
function FaceRow({ face, source }: { face: IdentityFace; source?: string }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: cropUrl } = useSignedMediaKey(face.cropKey);
  const { data: asset } = useAsset(face.sourceAssetId);
  const auth = authorization(face);
  const assetLabel = asset?.name || face.sourceAssetId;
  const atTime = formatDuration((face.frameTimeMs ?? 0) / 1000) || '0s';

  return (
    <li className={clsx(cardClass, 'flex items-start gap-3')}>
      {/*
        No alt text describing the face. The crop is of a person who may not be named yet,
        and inventing a description would put a claim about who they are into the
        accessibility tree. The row's own text carries the identifying facts.
      */}
      {cropUrl ? (
        <img
          src={cropUrl}
          alt=""
          className="h-16 w-16 shrink-0 rounded-lg object-cover"
          loading="lazy"
        />
      ) : (
        <div
          className="flex h-16 w-16 shrink-0 items-center justify-center rounded-lg bg-[var(--surface-border)]"
          title={t('FACES.CROP_UNAVAILABLE')}
        >
          <UserCog className="h-6 w-6 text-text-secondary" aria-hidden />
        </div>
      )}

      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {face.sourceAssetId ? (
            <Link
              to="/assets/$assetId"
              params={{ assetId: face.sourceAssetId }}
              className="min-w-0 truncate text-text hover:underline"
              title={assetLabel}
            >
              {assetLabel}
            </Link>
          ) : (
            <span className="min-w-0 truncate text-text-secondary">
              {t('FACES.SOURCE_UNKNOWN')}
            </span>
          )}
          <span className="shrink-0 text-xs text-text-secondary">{atTime}</span>
          <SourceBadge source={source} />
          {face.status && face.status !== 'active' ? (
            <Badge variant="warning">{face.status}</Badge>
          ) : null}
        </div>

        <p className="text-xs text-text-secondary">
          {t('FACES.INDEXED_AT', { when: formatDateTime(face.indexedAt) })}
          {face.faceModelVersion
            ? ` · ${t('FACES.MODEL_VERSION', { version: face.faceModelVersion })}`
            : ''}
        </p>

        <p className="flex items-center gap-1 text-xs text-text-secondary">
          <ShieldCheck className="h-3 w-3 shrink-0" aria-hidden />
          {/*
            Literal keys per branch rather than one interpolated key name. The i18n
            checker only sees static, dotted, UPPER_SNAKE literals, so a computed key
            would be invisible to it — and an unvalidated key is one that goes missing in
            French without anything failing.
          */}
          <span className="min-w-0 truncate" title={auth.value}>
            {auth.kind === 'review'
              ? t('FACES.AUTHORIZED_BY_REVIEW', { value: auth.value })
              : auth.kind === 'policy'
                ? t('FACES.AUTHORIZED_BY_POLICY', { value: auth.value })
                : t('FACES.AUTHORIZED_BY_UNKNOWN')}
          </span>
        </p>
      </div>
    </li>
  );
}

/** One recurring (global) face bound to the person: "Face 12 · bound by a name card". */
function GlobalFaceRow({ cluster }: { cluster: PersonFaceCluster }) {
  const { t } = useI18n(['entities', 'review']);
  // Literal keys per branch, so the i18n checker sees every one.
  const via =
    cluster.boundVia === 'card'
      ? t('FACE_PROFILE.VIA_CARD')
      : cluster.boundVia === 'confirmed'
        ? t('FACE_PROFILE.VIA_CONFIRMED')
        : cluster.boundVia === 'voice'
          ? t('FACE_PROFILE.VIA_VOICE')
          : '';
  return (
    <li
      className="flex items-center gap-2 text-sm text-text"
      data-testid={`global-face-${cluster.globalFaceId}`}
    >
      <ScanFace className="h-4 w-4 shrink-0 text-text-secondary" aria-hidden />
      {/* `review:` prefix: an unprefixed key resolves in `entities` only, which rendered the raw key. */}
      <span>{t('review:IDENTITY_QUEUE.FACE_CLUSTER_LABEL', { number: cluster.number })}</span>
      {via ? <span className="text-xs text-text-secondary">{via}</span> : null}
    </li>
  );
}

/** One place the face was seen: the hour or asset, by name, and when. */
function SeenInRow({ appearance }: { appearance: PersonFaceAppearance }) {
  const { data: asset } = useAsset(appearance.scopeAssetId);
  const label = asset?.name || appearance.scopeAssetId;
  return (
    <li className="flex items-center justify-between gap-2 text-sm">
      <Link
        to="/assets/$assetId"
        params={{ assetId: appearance.scopeAssetId }}
        className="min-w-0 truncate text-text hover:underline"
        title={label}
      >
        {label}
      </Link>
      {appearance.seenAt ? (
        <span className="shrink-0 text-xs text-text-secondary">
          {formatDateTime(appearance.seenAt)}
        </span>
      ) : null}
    </li>
  );
}

export interface FaceProfileSectionProps {
  entityId: string;
}

/**
 * The face profile panel for an identity.
 *
 * Renders nothing when the read fails — a deployment whose Entity Service predates the
 * route, or one with face analysis switched off entirely, should not grow a permanent
 * error card on every person.
 */
export function FaceProfileSection({ entityId }: FaceProfileSectionProps) {
  // A reader without `entities.faces:read` (the built-in Viewer) gets no panel at all:
  // the stored-faces read would be refused, and a panel built from the other two reads
  // alone would be a faces control with the faces missing. The inner component is only
  // mounted for a reader who may see them, so none of its requests are made otherwise.
  const { canRead } = useEntityFacePermissions();
  if (!canRead) return null;
  return <FaceProfilePanel entityId={entityId} />;
}

function FaceProfilePanel({ entityId }: FaceProfileSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const { data, isLoading, isError } = useEntityFaces(entityId);
  // Separate read, and it may legitimately fail (faces disabled for the deployment) while
  // the face list above succeeds. So it never gates the panel — it only adds the "no new
  // faces can be stored here" note when it resolves.
  const { data: collection } = useFaceCollection();
  // T3.6: sources, recurring faces, "Seen in" and the face mode. A failed read only hides
  // those parts; the stored faces above still show.
  const appearances = useFaceAppearances(entityId);
  const remove = useRemoveFaceEvidence(entityId);
  const { can } = usePermission();

  if (isError) return null;

  const faces = data?.items ?? [];
  const enrollmentOff = collection?.enrollmentEnabled === false;
  // Which index the faces live in only matters once the tenant has more than one — in a
  // single-index tenant "default" is the only answer and naming it is noise (Req 7.6).
  const homeIndexName =
    (collection?.indexCount ?? 0) > 1 && data?.homeIndexDisplayName
      ? data.homeIndexDisplayName
      : '';

  // Nothing stored and nothing storable: there is no fact to show, and an empty panel on
  // every person in a deployment that does not do face matching is noise.
  //
  // `!isLoading` guards the ORDER the two queries resolve in. The collection answers
  // first often enough, and while the faces query is still in flight `faces` is `[]` —
  // so an enrollment-off deployment that DOES hold historical vectors hid the panel and
  // then popped it back once they arrived. Waiting to know is cheaper than the flicker.
  //
  // The appearances read counts too: a person with no stored faces can still have
  // recurring faces bound to them, and "Remove face data" must stay reachable for those.
  // The panel stays hidden only once both reads say there is nothing to show.
  const pages = appearances.data?.pages ?? [];
  const first = pages[0];
  const sources = first?.faceSources ?? {};
  const clusters = first?.clusters ?? [];
  // `?? []` like the reads above: a page without `items` would put `undefined` rows in the list.
  const seenIn = pages.flatMap((page) => page.items ?? []);
  const mode = first?.mode;
  const hasFaceData = faces.length > 0 || clusters.length > 0;
  const appearancesPending = appearances.isLoading;

  if (!hasFaceData && seenIn.length === 0 && enrollmentOff && !isLoading && !appearancesPending) {
    return null;
  }

  const handleRemove = async () => {
    const confirmed = await confirm({
      title: t('FACE_PROFILE.REMOVE_FACE_DATA_CONFIRM_TITLE'),
      message: t('FACE_PROFILE.REMOVE_FACE_DATA_CONFIRM_BODY'),
      tone: 'danger',
      confirmLabel: t('FACE_PROFILE.REMOVE_FACE_DATA'),
    });
    if (!confirmed) return;
    remove.mutate(undefined, {
      onSuccess: () => toast.success(t('FACE_PROFILE.REMOVED')),
      onError: () => toast.error(t('FACE_PROFILE.REMOVE_FACE_DATA_ERROR')),
    });
  };

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold text-text">{t('FACES.TITLE')}</h2>
          {homeIndexName ? (
            <Badge variant="default" aria-label={t('FACES.HOME_INDEX', { name: homeIndexName })}>
              {t('FACES.HOME_INDEX', { name: homeIndexName })}
            </Badge>
          ) : null}
        </div>
      </div>

      {enrollmentOff ? (
        <p className="text-xs text-text-secondary">{t('FACES.ENROLLMENT_OFF')}</p>
      ) : null}
      {mode === 'off' ? (
        <p className="text-xs text-text-secondary">{t('FACE_PROFILE.MODE_OFF')}</p>
      ) : mode === 'hour_only' ? (
        <p className="text-xs text-text-secondary">{t('FACE_PROFILE.MODE_HOUR_ONLY')}</p>
      ) : null}

      {isLoading ? (
        <p className="text-sm text-text-secondary">{t('LOADING')}</p>
      ) : faces.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('FACES.EMPTY')}</p>
      ) : (
        <ul className="space-y-2">
          {faces.map((face) => (
            <FaceRow key={face.faceId} face={face} source={sources[face.faceId]} />
          ))}
        </ul>
      )}

      {clusters.length > 0 ? (
        <div className={clsx(cardClass, 'space-y-1')}>
          <h3 className="text-xs font-semibold text-text-secondary">
            {t('FACE_PROFILE.GLOBAL_FACES')}
          </h3>
          <ul className="space-y-1" aria-label={t('FACE_PROFILE.GLOBAL_FACES')}>
            {clusters.map((cluster) => (
              <GlobalFaceRow key={cluster.globalFaceId} cluster={cluster} />
            ))}
          </ul>
        </div>
      ) : null}

      {appearances.isSuccess ? (
        <div className={clsx(cardClass, 'space-y-1')}>
          <h3 className="text-xs font-semibold text-text-secondary">{t('FACE_PROFILE.SEEN_IN')}</h3>
          {seenIn.length === 0 ? (
            <p className="text-sm text-text-secondary">{t('FACE_PROFILE.SEEN_IN_EMPTY')}</p>
          ) : (
            <ul className="space-y-1" aria-label={t('FACE_PROFILE.SEEN_IN')}>
              {seenIn.map((appearance) => (
                <SeenInRow
                  key={`${appearance.scopeAssetId}/${appearance.sourceAssetId ?? ''}`}
                  appearance={appearance}
                />
              ))}
            </ul>
          )}
          {appearances.hasNextPage ? (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => void appearances.fetchNextPage()}
              isDisabled={appearances.isFetchingNextPage}
            >
              {t('common:ACTIONS.LOAD_MORE')}
            </Button>
          ) : null}
        </div>
      ) : null}

      {hasFaceData && can('update', 'Entity') ? (
        <Button
          variant="secondary"
          size="sm"
          onPress={() => void handleRemove()}
          isDisabled={remove.isPending}
        >
          {t('FACE_PROFILE.REMOVE_FACE_DATA')}
        </Button>
      ) : null}
    </section>
  );
}
