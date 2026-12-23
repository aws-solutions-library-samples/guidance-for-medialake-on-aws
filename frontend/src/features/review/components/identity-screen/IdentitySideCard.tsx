/**
 * IdentitySideCard — one side of an identity question.
 *
 * A side is either a person or a cluster nobody has named yet. A person side shows who
 * they are so a reviewer can decide without leaving the screen: name, other names, photo,
 * the facts the tenant chose for a person card, totals, stored faces, voice clips, the
 * assets they appear in, and the records they are linked to by type. A cluster side has no
 * record to read, so it shows its number and the evidence from the asset it was found in.
 *
 * Person records are read only for a reviewer who may read entities. Anyone else gets the
 * name the question itself carries and a line saying why the rest is missing. Every part
 * of a person card is its own read and fails on its own: a reviewer who may not read
 * faces still gets the name and the assets.
 */

import { Link } from '@tanstack/react-router';
import { ArrowUpRight } from 'lucide-react';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import { useSignedMediaKey } from '@/features/asset-detail/api/playback';
import { useAsset } from '@/features/asset-detail/api/queries';
import { segmentsFromPages, useNamespaceSegments } from '@/features/asset-detail/api/segments';
import {
  totalScreenTimeMs,
  useEntity,
  useEntityFaces,
  useEntityRelationships,
  useEntityRollups,
  useEntityTypes,
  usePersonVoices,
  useSectionAssets,
  type PersonVoiceAppearance,
} from '@/features/entities/api';
import { useAssetTitles } from '@/features/entities/api/assetTitles';
import { IdentityBadges } from '@/features/entities/components/IdentityBadges';
import { entityCardColumnPaths, summaryColumns } from '@/features/entities/model/entityCard';
import { SPEAKER_TURNS_NAMESPACE, speakerTurns } from '@/features/entities/model/voiceTurns';
import { Avatar, Badge, Skeleton, Surface } from '@/shared/components/ui/primitives';
import { getInitials } from '@/shared/utils';
import { formatDuration, formatTimecode } from '@/shared/utils/format';
import type { IdentityProposalEvidence, IdentityProposalSubject } from '../../types/review';
import { clusterNumber } from '../../utils/identity-logic';
import {
  cardFacts,
  evidenceForSide,
  groupRelated,
  humanizeFieldKey,
  isPersonSide,
} from '../../utils/identity-screen';
import { IdentityEvidenceStrip } from './IdentityEvidenceStrip';
import { PlayMomentButton, type MomentPlayback } from './PlayMomentButton';

/** How many of each list a card shows before pointing at the person page. */
const MAX_FACTS = 5;
const MAX_FACES = 4;
const MAX_VOICE_CLIPS = 2;
const MAX_ASSETS = 3;
/** Link rows read for the card: one per link, so several can name the same asset. */
const LINKED_ASSET_PAGE = 25;
const MAX_RELATED = 6;

// `--color-primary-text` is the AA-safe text form of the primary colour on a card.
const linkClass =
  'font-medium text-[var(--color-primary-text,var(--color-primary))] hover:underline';
const sectionTitleClass = 'text-xs font-semibold uppercase tracking-wider text-text-secondary';

/** One stored face of the person. */
function FaceCrop({ cropKey }: { cropKey: string }) {
  const { data: cropUrl, isLoading } = useSignedMediaKey(cropKey);
  if (isLoading) return <Skeleton className="h-12 w-12 rounded-md" />;
  // A crop that could not be signed (expired, or not readable by this reviewer) is left
  // out; the face count above still says it exists.
  if (!cropUrl) return null;
  /*
    No alt text describing the face: the list's label says these are the stored faces,
    and a description would only restate the person's name beside it.
  */
  return <img src={cropUrl} alt="" className="h-12 w-12 rounded-md object-cover" loading="lazy" />;
}

/**
 * One place this person's voice is heard: the asset, the moment of their first turn in
 * it, and a button that plays it in place.
 */
function VoiceClip({
  appearance,
  playing,
  onPlay,
}: { appearance: PersonVoiceAppearance } & MomentPlayback) {
  const { t } = useI18n('review');
  const assetId = appearance.hourAssetId;
  // The lane read waits for the asset read (it needs the asset's timeline), so this reads
  // the asset too: a failed asset read means the lane will never answer.
  const asset = useAsset(assetId);
  const lane = useNamespaceSegments(assetId, SPEAKER_TURNS_NAMESPACE, 'production', {
    autoFetchAll: true,
  });
  // A failed or forbidden asset read leaves the id, so the clip still says which asset.
  const title = asset.data?.name || assetId;
  const settled = asset.isError || lane.isError || (lane.isSuccess && !lane.hasNextPage);
  if (!settled) return <Skeleton className="h-7 w-full" />;

  // The earliest turn this voice speaks in the asset. With the turns unreadable or none
  // found, the clip opens the asset at its start: the voice is still in there.
  const turns = speakerTurns(segmentsFromPages(lane.data), [appearance]);
  const firstMs = turns.reduce<number | null>(
    (earliest, row) => (earliest === null || row.startMs < earliest ? row.startMs : earliest),
    null
  );
  const time = firstMs !== null ? formatTimecode(firstMs) : null;
  return (
    <div className="flex items-center gap-2 text-sm">
      <Link
        to="/assets/$assetId"
        params={{ assetId }}
        search={firstMs !== null ? { t: firstMs / 1000 } : {}}
        aria-label={
          time
            ? t('IDENTITY_SCREEN.OPEN_ASSET_AT', { title, time })
            : t('IDENTITY_SCREEN.OPEN_ASSET', { title })
        }
        className={`${linkClass} min-w-0 truncate`}
      >
        {title}
      </Link>
      {time ? (
        <span className="shrink-0 text-xs tabular-nums text-text-secondary">{time}</span>
      ) : null}
      <PlayMomentButton
        moment={{ assetId, timeMs: firstMs }}
        title={title}
        playing={playing}
        onPlay={onPlay}
        className="ml-auto shrink-0"
      />
    </div>
  );
}

function PersonSide({
  entityId,
  fallbackName,
  playing,
  onPlay,
}: { entityId: string; fallbackName?: string | null } & MomentPlayback) {
  const { t } = useI18n('review');
  const entity = useEntity(entityId);
  const rollups = useEntityRollups(entityId);
  const faces = useEntityFaces(entityId);
  const voices = usePersonVoices(entityId);
  const relationships = useEntityRelationships(entityId);
  const linkedAssets = useSectionAssets(entityId, { pageSize: LINKED_ASSET_PAGE });
  const types = useEntityTypes();

  const person = entity.data;
  const name = person?.name || fallbackName || entityId;

  // The facts: the columns the tenant put on a person card, then the record's own short
  // values. Every authored column is asked for, not the card's first three, because the
  // header here already shows the seeded ones (kind, verification, other names).
  const presentation =
    types.data?.find((type) => type.id === person?.entityTypeId)?.presentation ?? null;
  const columns = person
    ? summaryColumns(person, presentation, undefined, entityCardColumnPaths(presentation))
    : [];
  const facts = cardFacts(columns, person?.metadata, MAX_FACTS);

  // The assets this person is in: on screen first (ranked by screen time), then heard.
  const assetRows = new Map<string, { assetId: string; screenTimeMs: number }>();
  for (const row of rollups.data?.assets ?? []) {
    assetRows.set(row.dimensionId, {
      assetId: row.dimensionId,
      screenTimeMs: row.totalScreenTimeMs || 0,
    });
  }
  for (const cluster of voices.data ?? []) {
    for (const appearance of cluster.appearances) {
      if (!assetRows.has(appearance.hourAssetId)) {
        assetRows.set(appearance.hourAssetId, { assetId: appearance.hourAssetId, screenTimeMs: 0 });
      }
    }
  }
  // Then the assets the person is linked to: a name card or a transcript names people
  // with no face or voice record at all, and those links are the only ones they have.
  for (const row of linkedAssets.data?.items ?? []) {
    if (!row.display.tombstone && !assetRows.has(row.assetId)) {
      assetRows.set(row.assetId, { assetId: row.assetId, screenTimeMs: 0 });
    }
  }
  const assets = [...assetRows.values()];
  const shownAssets = assets.slice(0, MAX_ASSETS);
  const titles = useAssetTitles(shownAssets.map((row) => row.assetId));

  // Each asset counted once. The record's own `assetCount` counts links (an interview
  // links a person once per role and turn), so one episode read as many; it is not used.
  // While more link rows are unread the count is a floor, and the card says so.
  const moreLinksUnread = Boolean(linkedAssets.data?.pagination?.hasMore);
  const assetCount = Math.max(rollups.data?.tenant?.assetCount ?? 0, assets.length);
  const screenTimeMs = totalScreenTimeMs(rollups.data);
  const voiceCount = voices.data?.length ?? 0;
  const faceCount = faces.data?.faceCount ?? 0;
  const faceCrops = (faces.data?.items ?? [])
    .flatMap((face) => (face.cropKey ? [face.cropKey] : []))
    .slice(0, MAX_FACES);
  // One clip per voice, the first place each is heard, so two voices give two samples.
  const voiceClips = (voices.data ?? [])
    .flatMap((cluster) => cluster.appearances.slice(0, 1))
    .slice(0, MAX_VOICE_CLIPS);

  // The linked records, by type. An end's type is an entity type id; its label is the
  // catalog's name for that type, else the id in plain words.
  const related = groupRelated(
    (relationships.data ?? []).map((rel) => {
      const outgoing = rel.sourceId === entityId;
      const display = outgoing ? rel.targetDisplay : rel.sourceDisplay;
      return {
        id: outgoing ? rel.targetId : rel.sourceId,
        type: outgoing ? rel.targetType : rel.sourceType,
        name: display?.name,
        status: display?.status,
      };
    }),
    MAX_RELATED
  );
  const typeLabel = (typeId: string) =>
    types.data?.find((type) => type.id === typeId)?.displayName ||
    (typeId ? humanizeFieldKey(typeId) : t('IDENTITY_SCREEN.RELATED_OTHER'));

  return (
    <>
      <header className="flex items-start gap-3">
        <Avatar size="md" src={person?.thumbnail} alt="" initials={getInitials(name, '')} />
        <div className="min-w-0 flex-1 space-y-1">
          <h3 className="truncate text-base font-semibold text-text" title={name}>
            {name}
          </h3>
          {person?.aliases && person.aliases.length > 0 ? (
            <p className="truncate text-xs text-text-secondary">
              {t('IDENTITY_SCREEN.ALSO', { names: person.aliases.join(', ') })}
            </p>
          ) : null}
          <IdentityBadges
            identityKind={person?.identityKind}
            verificationState={person?.verificationState}
          />
        </div>
      </header>

      {entity.isError ? (
        <p className="text-xs text-text-secondary" role="status">
          {t('IDENTITY_SCREEN.PERSON_UNAVAILABLE')}
        </p>
      ) : null}

      {entity.isLoading ? <Skeleton className="h-10 w-full" /> : null}

      {facts.length > 0 ? (
        <dl
          className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-sm"
          aria-label={t('IDENTITY_SCREEN.FACTS')}
        >
          {facts.map((fact) => (
            <div key={fact.key} className="contents">
              <dt className="text-text-secondary">{fact.label}</dt>
              <dd className="truncate text-text" title={fact.value}>
                {fact.value}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}

      {assetCount > 0 || screenTimeMs > 0 || voiceCount > 0 || faceCount > 0 ? (
        <ul className="flex flex-wrap gap-1.5">
          {assetCount > 0 ? (
            <li>
              <Badge>
                {t(
                  moreLinksUnread
                    ? 'IDENTITY_SCREEN.TOTAL_ASSETS_AT_LEAST'
                    : 'IDENTITY_SCREEN.TOTAL_ASSETS',
                  { count: assetCount }
                )}
              </Badge>
            </li>
          ) : null}
          {screenTimeMs > 0 ? (
            <li>
              <Badge>
                {t('IDENTITY_SCREEN.TOTAL_SCREEN_TIME', {
                  duration: formatDuration(screenTimeMs / 1000),
                })}
              </Badge>
            </li>
          ) : null}
          {voiceCount > 0 ? (
            <li>
              <Badge>{t('IDENTITY_SCREEN.TOTAL_VOICES', { count: voiceCount })}</Badge>
            </li>
          ) : null}
          {faceCount > 0 ? (
            <li>
              <Badge>{t('IDENTITY_SCREEN.TOTAL_FACES', { count: faceCount })}</Badge>
            </li>
          ) : null}
        </ul>
      ) : null}

      {faceCrops.length > 0 ? (
        <ul className="flex flex-wrap gap-1.5" aria-label={t('IDENTITY_SCREEN.STORED_FACES')}>
          {faceCrops.map((cropKey) => (
            <li key={cropKey}>
              <FaceCrop cropKey={cropKey} />
            </li>
          ))}
        </ul>
      ) : null}

      {voiceClips.length > 0 ? (
        <section className="space-y-1">
          <h4 className={sectionTitleClass}>{t('IDENTITY_SCREEN.VOICE_CLIPS')}</h4>
          <ul className="space-y-0.5">
            {voiceClips.map((appearance) => (
              <li key={`${appearance.hourAssetId}-${appearance.hourSpeakerId}`}>
                <VoiceClip appearance={appearance} playing={playing} onPlay={onPlay} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="space-y-1">
        <h4 className={sectionTitleClass}>{t('IDENTITY_SCREEN.ASSETS')}</h4>
        {rollups.isLoading || voices.isLoading ? (
          <Skeleton className="h-8 w-full" />
        ) : shownAssets.length === 0 ? (
          <p className="text-xs text-text-secondary">{t('IDENTITY_SCREEN.ASSETS_NONE')}</p>
        ) : (
          <ul className="space-y-0.5 text-sm">
            {shownAssets.map((row) => {
              // A failed or forbidden title read leaves the id.
              const title = titles[row.assetId] ?? row.assetId;
              return (
                <li key={row.assetId} className="flex items-center gap-2">
                  <Link
                    to="/assets/$assetId"
                    params={{ assetId: row.assetId }}
                    aria-label={t('IDENTITY_SCREEN.OPEN_ASSET', { title })}
                    className={`${linkClass} min-w-0 truncate`}
                  >
                    {title}
                  </Link>
                  {row.screenTimeMs > 0 ? (
                    <span className="shrink-0 text-xs tabular-nums text-text-secondary">
                      {t('IDENTITY_SCREEN.TOTAL_SCREEN_TIME', {
                        duration: formatDuration(row.screenTimeMs / 1000),
                      })}
                    </span>
                  ) : null}
                  <PlayMomentButton
                    moment={{ assetId: row.assetId }}
                    title={title}
                    playing={playing}
                    onPlay={onPlay}
                    className="ml-auto shrink-0"
                  />
                </li>
              );
            })}
          </ul>
        )}
        {shownAssets.length > 0 && (moreLinksUnread || assetCount > shownAssets.length) ? (
          <p className="text-xs text-text-secondary">
            {moreLinksUnread
              ? t('IDENTITY_SCREEN.ASSETS_MORE_UNCOUNTED')
              : t('IDENTITY_SCREEN.ASSETS_MORE', { count: assetCount - shownAssets.length })}
          </p>
        ) : null}
      </section>

      {related.length > 0 ? (
        <section className="space-y-1">
          <h4 className={sectionTitleClass}>{t('IDENTITY_SCREEN.RELATED')}</h4>
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-sm">
            {related.map((group) => (
              <div key={group.type || 'other'} className="contents">
                <dt className="text-text-secondary">{typeLabel(group.type)}</dt>
                <dd className="flex min-w-0 flex-wrap gap-x-3">
                  {group.items.map((item) => (
                    <Link
                      key={item.id}
                      to="/metadata/entities/$entityId"
                      params={{ entityId: item.id }}
                      className={linkClass}
                    >
                      {item.name}
                    </Link>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      ) : null}

      <Link
        to="/metadata/entities/$entityId"
        params={{ entityId }}
        className={`${linkClass} inline-flex items-center gap-1 text-sm`}
      >
        {t('IDENTITY_SCREEN.OPEN_PERSON')}
        <ArrowUpRight size={14} aria-hidden="true" />
      </Link>
    </>
  );
}

/**
 * A person side for a reviewer who may not read entities: the name the question itself
 * carries, and why nothing else is shown. No person record is read and no link to one is
 * offered.
 */
function RestrictedPersonSide({ name }: { name?: string | null }) {
  const { t } = useI18n('review');
  const shown = name?.trim() || t('IDENTITY_SCREEN.PERSON_NO_NAME');
  return (
    <>
      <header className="flex items-start gap-3">
        <Avatar size="md" initials={getInitials(shown, '')} />
        <div className="min-w-0 flex-1 space-y-1">
          <h3 className="truncate text-base font-semibold text-text" title={shown}>
            {shown}
          </h3>
        </div>
      </header>
      <p className="text-xs text-text-secondary" role="status">
        {t('IDENTITY_SCREEN.NO_ENTITY_ACCESS')}
      </p>
    </>
  );
}

function ClusterSide({
  subject,
  evidence,
  kind,
  playing,
  onPlay,
}: {
  subject: IdentityProposalSubject;
  evidence: readonly IdentityProposalEvidence[];
  kind: string;
} & MomentPlayback) {
  const { t } = useI18n('review');
  const isFace = Boolean(subject.clusterId?.startsWith('fc_'));
  const number = clusterNumber(subject.clusterId);
  const name = number
    ? t(isFace ? 'IDENTITY_QUEUE.FACE_CLUSTER_LABEL' : 'IDENTITY_QUEUE.VOICE_CLUSTER_LABEL', {
        number,
      })
    : (subject.clusterId ?? subject.name ?? subject.role);
  const assetId = subject.hourAssetId ?? null;
  const titles = useAssetTitles(assetId ? [assetId] : []);
  const title = assetId ? (titles[assetId] ?? assetId) : null;
  // The moments this cluster was found at. With none, the card still names its asset.
  const own = evidenceForSide(subject, evidence);

  return (
    <>
      <header className="flex items-start gap-3">
        <Avatar size="md" initials="?" />
        <div className="min-w-0 flex-1 space-y-1">
          <h3 className="truncate text-base font-semibold text-text">{name}</h3>
          <p className="text-xs text-text-secondary">{t('IDENTITY_SCREEN.UNNAMED')}</p>
        </div>
      </header>

      {own.length > 0 ? (
        <section className="space-y-1">
          <h4 className={sectionTitleClass}>{t('IDENTITY_SCREEN.FOUND_AT')}</h4>
          <IdentityEvidenceStrip
            evidence={own}
            kind={kind}
            showHeading={false}
            playing={playing}
            onPlay={onPlay}
          />
        </section>
      ) : assetId && title ? (
        <section className="space-y-1">
          <h4 className={sectionTitleClass}>{t('IDENTITY_SCREEN.ASSETS')}</h4>
          <p className="flex items-center gap-2 text-sm">
            <Link
              to="/assets/$assetId"
              params={{ assetId }}
              aria-label={t('IDENTITY_SCREEN.OPEN_ASSET', { title })}
              className={`${linkClass} min-w-0 truncate`}
            >
              {title}
            </Link>
            <PlayMomentButton
              moment={{ assetId }}
              title={title}
              playing={playing}
              onPlay={onPlay}
            />
          </p>
        </section>
      ) : null}
    </>
  );
}

export interface IdentitySideCardProps extends MomentPlayback {
  subject: IdentityProposalSubject;
  /** The question's evidence; a cluster side shows the entries from its own asset. */
  evidence: readonly IdentityProposalEvidence[];
  /** The question's kind (`face.*` evidence reads "Seen in", the rest "Heard in"). */
  kind: string;
}

export function IdentitySideCard({
  subject,
  evidence,
  kind,
  playing,
  onPlay,
}: IdentitySideCardProps) {
  const { can } = usePermission();
  const person = isPersonSide(subject) && subject.entityId ? subject.entityId : null;
  return (
    <Surface variant="card" className="flex min-w-0 flex-col gap-3 p-4">
      {person === null ? (
        <ClusterSide
          subject={subject}
          evidence={evidence}
          kind={kind}
          playing={playing}
          onPlay={onPlay}
        />
      ) : can('read', 'Entity') ? (
        <PersonSide
          entityId={person}
          fallbackName={subject.name}
          playing={playing}
          onPlay={onPlay}
        />
      ) : (
        <RestrictedPersonSide name={subject.name} />
      )}
    </Surface>
  );
}
