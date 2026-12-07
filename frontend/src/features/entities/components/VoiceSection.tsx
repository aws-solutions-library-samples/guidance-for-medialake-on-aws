/**
 * A person's voice data: the older per-person voiceprints
 * and the global voice-registry clusters bound to the person.
 *
 * Stored voiceprints are `voice` evidence bindings, stored only for a speaker that name
 * evidence bound to this person; they are summarised by source hour. Voice-registry clusters come
 * from `GET /entities/{id}/voices`: each is one voice the registry recognises across
 * hours, with how and when it was bound and every hour it was heard in. An hour's turns
 * are the rows of its `audio.speaker-turns` lane for that hour speaker, so each hour
 * links to the asset page at the first turn with the span to the last one marked.
 *
 * "Remove voice data" detaches every binding, deletes the vectors behind them and
 * deletes the bound clusters; "Unbind" (identity review) detaches one cluster from the
 * person and keeps its samples.
 *
 * Shown only while the tenant's voiceprint switch is effectively `persistent`: with the
 * switch off nothing is kept (switching it off purges what was), so an empty section
 * would describe a feature that is not running. The binding detail stays in
 * `EvidenceSection`, which lists every modality's rows.
 */

import { Link } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { AudioLines } from 'lucide-react';
import { usePermission } from '@/authorization';
import { useAsset } from '@/features/asset-detail/api/queries';
import {
  segmentsFromPages,
  useNamespaceSegments,
  type SegmentItem,
} from '@/features/asset-detail/api/segments';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import { Button, toast } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils';
import { edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import {
  useEntityEvidence,
  useEntityRelationships,
  usePersonVoices,
  useRemoveVoiceEvidence,
  useUnbindVoice,
  useVoiceprintSettings,
  type EntityRelationship,
  type EvidenceBinding,
  type PersonVoiceAppearance,
  type PersonVoiceCluster,
} from '../api';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

const TIME_LINK =
  'rounded text-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]';

/** The lane a live hour's speaker turns are written to. */
const SPEAKER_TURNS_NAMESPACE = 'audio.speaker-turns';

/** The grants that satisfy `reviews.identity:decide` (the backend's resource matcher). */
const IDENTITY_DECIDE_SCOPES = [
  'reviews.identity:decide',
  'reviews.identity:*',
  'reviews.*:decide',
  'reviews.*:*',
  '*:decide',
  '*:*',
] as const;

/** Seconds as `hh:mm:ss`, the way the interview timing reads. */
function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor((total % 3600) / 60))}:${pad(total % 60)}`;
}

/** One source hour the person's voice was stored from, with its newest bind time. */
function SourceRow({ assetId, attachedAt }: { assetId: string; attachedAt: string }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: asset } = useAsset(assetId);
  return (
    <li className="flex flex-wrap items-center gap-2 text-xs text-text-secondary">
      <span className="truncate">{asset?.name || assetId}</span>
      <span>{t('VOICE.ATTACHED_AT', { when: formatDateTime(attachedAt) })}</span>
    </li>
  );
}

/** Active voice bindings grouped by source hour, newest bind time first. */
function bySource(bindings: EvidenceBinding[]): { assetId: string; attachedAt: string }[] {
  const newest = new Map<string, string>();
  for (const binding of bindings) {
    const assetId = binding.sourceAssetId ?? '';
    if (!assetId) continue;
    const seen = newest.get(assetId);
    if (!seen || binding.attachedAt > seen) newest.set(assetId, binding.attachedAt);
  }
  return [...newest.entries()]
    .map(([assetId, attachedAt]) => ({ assetId, attachedAt }))
    .sort((a, b) => (a.attachedAt < b.attachedAt ? 1 : -1));
}

/** One hour a cluster was heard in: its hour speakers there, newest heard first. */
interface HourAppearance {
  hourAssetId: string;
  sourceAssetId: string | null;
  heardAt: string | null;
  speakers: { assignmentId: string; hourSpeakerId: string }[];
}

function byHour(appearances: PersonVoiceAppearance[]): HourAppearance[] {
  const hours = new Map<string, HourAppearance>();
  for (const a of appearances) {
    const hour = hours.get(a.hourAssetId) ?? {
      hourAssetId: a.hourAssetId,
      sourceAssetId: a.sourceAssetId ?? null,
      heardAt: a.heardAt ?? null,
      speakers: [],
    };
    hour.speakers.push({ assignmentId: a.assignmentId, hourSpeakerId: a.hourSpeakerId });
    if (a.heardAt && (!hour.heardAt || a.heardAt > hour.heardAt)) hour.heardAt = a.heardAt;
    hours.set(a.hourAssetId, hour);
  }
  return [...hours.values()].sort((a, b) => ((a.heardAt ?? '') < (b.heardAt ?? '') ? 1 : -1));
}

/** The hour's turn rows spoken by one of these hour speakers, in time order. */
function turnsOf(rows: SegmentItem[], speakers: HourAppearance['speakers']): SegmentItem[] {
  const wanted = new Set(speakers.map((s) => `${s.assignmentId}/${s.hourSpeakerId}`));
  return rows.filter((row) => {
    const assignment = row.payload?.speakerAssignmentId;
    const speaker = row.payload?.speaker;
    return (
      typeof assignment === 'string' &&
      typeof speaker === 'string' &&
      wanted.has(`${assignment}/${speaker}`)
    );
  });
}

/** One hour of a cluster: its name, source, turn count and a link to the turns' span. */
function HourRow({ hour }: { hour: HourAppearance }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: asset } = useAsset(hour.hourAssetId);
  const { data: source } = useAsset(hour.sourceAssetId ?? '', {
    enabled: !!hour.sourceAssetId && hour.sourceAssetId !== hour.hourAssetId,
  });
  const lane = useNamespaceSegments(hour.hourAssetId, SPEAKER_TURNS_NAMESPACE, 'production', {
    autoFetchAll: true,
  });
  const loaded = lane.isSuccess && !lane.hasNextPage;
  const turns = loaded ? turnsOf(segmentsFromPages(lane.data), hour.speakers) : [];
  const first = turns[0];
  const last = turns.reduce<SegmentItem | undefined>(
    (latest, row) => (!latest || row.endMs > latest.endMs ? row : latest),
    undefined
  );
  const name = asset?.name || hour.hourAssetId;
  const startSeconds = first ? first.startMs / 1000 : null;
  const endSeconds = last ? last.endMs / 1000 : null;

  let turnsText: string | null = null;
  if (lane.isError) turnsText = t('VOICE.TURNS_UNAVAILABLE');
  else if (loaded) turnsText = t('VOICE.TURNS', { count: turns.length });

  return (
    <li className="space-y-0.5 text-xs text-text-secondary">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <Link
          to="/assets/$assetId"
          params={{ assetId: hour.hourAssetId }}
          search={
            startSeconds === null
              ? {}
              : {
                  t: startSeconds,
                  ...(endSeconds !== null && endSeconds > startSeconds ? { te: endSeconds } : {}),
                }
          }
          aria-label={
            startSeconds === null
              ? t('VOICE.OPEN_HOUR', { name })
              : t('VOICE.OPEN_AT', { name, time: clock(startSeconds) })
          }
          className={clsx(TIME_LINK, 'truncate font-medium')}
        >
          {name}
        </Link>
        {turnsText ? <span>{turnsText}</span> : null}
        {startSeconds !== null && endSeconds !== null ? (
          <span className="font-mono">
            {t('VOICE.TURN_RANGE', { start: clock(startSeconds), end: clock(endSeconds) })}
          </span>
        ) : null}
      </p>
      {source || hour.heardAt ? (
        <p className="flex flex-wrap items-center gap-x-2">
          {source ? (
            <span>{t('VOICE.SOURCE', { name: source.name || hour.sourceAssetId })}</span>
          ) : null}
          {hour.heardAt ? (
            <span>{t('VOICE.HEARD_AT', { when: formatDateTime(hour.heardAt) })}</span>
          ) : null}
        </p>
      ) : null}
    </li>
  );
}

/** One whole-asset diarizer label an interview resolved to this person. */
interface AssetSpeaker {
  assetId: string;
  speakerId: string;
  /** The earliest and latest edge times, used until the turns lane answers. */
  startSeconds: number | null;
  endSeconds: number | null;
}

/** A diarizer label as a reader knows it: `SPEAKER_05` is the sixth speaker. */
function speakerNumber(speakerId: string): number | null {
  const match = /^(?:speaker|spk)[_\s-]?(\d+)$/i.exec(speakerId);
  return match ? Number(match[1]) + 1 : null;
}

/**
 * The person's speakers on whole assets: each asset's `has-participant` edges to this person
 * that carry a diarizer label (`speakerId`), one entry per (asset, label).
 *
 * A VoD run diarizes the whole asset once and extracts its interviews from those labels, so
 * the label names this person's voice across the asset. Nothing enrols it in the voice
 * registry, so without this the section said "no voice data" for a person heard in three
 * programmes.
 */
function assetSpeakersOf(relationships: readonly EntityRelationship[]): AssetSpeaker[] {
  const byKey = new Map<string, AssetSpeaker>();
  for (const rel of relationships) {
    if (rel.relationshipType !== 'has-participant' || rel.sourceType !== 'asset') continue;
    if (rel.direction && rel.direction !== 'incoming') continue;
    const speakerId = rel.metadata?.speakerId;
    // Only a whole-run diarizer label (`SPEAKER_05`) names one voice across its asset. A live
    // hour's speakers (`H3`) are the registry's clusters above, and a live window's label
    // (`w54_spk_1`) names a voice inside one window only.
    if (typeof speakerId !== 'string' || speakerNumber(speakerId.trim()) === null) continue;
    const key = `${rel.sourceId}/${speakerId}`;
    const start = edgeTimeToSeconds(rel.metadata?.startTime);
    const end = edgeTimeToSeconds(rel.metadata?.endTime);
    const entry = byKey.get(key) ?? {
      assetId: rel.sourceId,
      speakerId: speakerId.trim(),
      startSeconds: null,
      endSeconds: null,
    };
    if (start !== null && (entry.startSeconds === null || start < entry.startSeconds)) {
      entry.startSeconds = start;
    }
    if (end !== null && (entry.endSeconds === null || end > entry.endSeconds)) {
      entry.endSeconds = end;
    }
    byKey.set(key, entry);
  }
  return [...byKey.values()].sort((a, b) =>
    a.assetId === b.assetId
      ? a.speakerId.localeCompare(b.speakerId)
      : a.assetId.localeCompare(b.assetId)
  );
}

/** One asset the person speaks in: its name, the turns under that label and a link to the first. */
function AssetSpeakerRow({ speaker }: { speaker: AssetSpeaker }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: asset } = useAsset(speaker.assetId);
  const lane = useNamespaceSegments(speaker.assetId, SPEAKER_TURNS_NAMESPACE, 'production', {
    autoFetchAll: true,
  });
  const loaded = lane.isSuccess && !lane.hasNextPage;
  // A whole-asset run's rows carry the label alone; a live hour's carry an assignment too,
  // and those are the registry's (the clusters above), not this row's.
  const turns = loaded
    ? segmentsFromPages(lane.data).filter(
        (row) => row.payload?.speaker === speaker.speakerId && !row.payload?.speakerAssignmentId
      )
    : [];
  const first = turns[0];
  const last = turns.reduce<SegmentItem | undefined>(
    (latest, row) => (!latest || row.endMs > latest.endMs ? row : latest),
    undefined
  );
  const startSeconds = first ? first.startMs / 1000 : speaker.startSeconds;
  const endSeconds = last ? last.endMs / 1000 : speaker.endSeconds;
  const name = asset?.name || speaker.assetId;
  const number = speakerNumber(speaker.speakerId);
  const label =
    number === null
      ? t('VOICE.ASSET_SPEAKER_AS', { speaker: speaker.speakerId })
      : t('VOICE.ASSET_SPEAKER_NUMBER', { number });

  let turnsText: string | null = null;
  if (lane.isError) turnsText = t('VOICE.TURNS_UNAVAILABLE');
  else if (loaded && turns.length > 0) turnsText = t('VOICE.TURNS', { count: turns.length });

  return (
    <li className="space-y-0.5 text-xs text-text-secondary">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <Link
          to="/assets/$assetId"
          params={{ assetId: speaker.assetId }}
          search={
            startSeconds === null
              ? {}
              : {
                  t: startSeconds,
                  ...(endSeconds !== null && endSeconds > startSeconds ? { te: endSeconds } : {}),
                }
          }
          aria-label={
            startSeconds === null
              ? t('VOICE.OPEN_HOUR', { name })
              : t('VOICE.OPEN_AT', { name, time: clock(startSeconds) })
          }
          className={clsx(TIME_LINK, 'truncate font-medium')}
        >
          {name}
        </Link>
        <span>{label}</span>
        {turnsText ? <span>{turnsText}</span> : null}
        {startSeconds !== null && endSeconds !== null ? (
          <span className="font-mono">
            {t('VOICE.TURN_RANGE', { start: clock(startSeconds), end: clock(endSeconds) })}
          </span>
        ) : null}
      </p>
    </li>
  );
}

/** One voice cluster bound to the person, with the hours it was heard in. */
function ClusterCard({
  cluster,
  canUnbind,
  onUnbind,
  unbinding,
}: {
  cluster: PersonVoiceCluster;
  canUnbind: boolean;
  onUnbind: (globalSpeakerId: string) => void;
  unbinding: boolean;
}) {
  const { t } = useI18n(['entities', 'common']);
  const hours = byHour(cluster.appearances);
  const when = cluster.boundAt ? formatDateTime(cluster.boundAt) : '';
  let bound = t('VOICE.BOUND_OTHER', { when });
  if (cluster.boundVia === 'card') bound = t('VOICE.BOUND_CARD', { when });
  else if (cluster.boundVia === 'confirmed') bound = t('VOICE.BOUND_CONFIRMED', { when });
  return (
    <li className="space-y-1.5 border-t border-[var(--surface-border)] pt-2 first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 space-y-0.5">
          <p className="text-sm text-text">
            {t('VOICE.CLUSTER_TITLE', { number: cluster.number })}
          </p>
          <p className="text-xs text-text-secondary">
            {bound}
            {' · '}
            {t('VOICE.SAMPLES', { count: cluster.sampleCount })}
          </p>
        </div>
        {canUnbind ? (
          <Button
            variant="secondary"
            size="sm"
            onPress={() => onUnbind(cluster.globalSpeakerId)}
            isDisabled={unbinding}
          >
            {t('VOICE.UNBIND')}
          </Button>
        ) : null}
      </div>
      {hours.length > 0 ? (
        <ul className="space-y-1" aria-label={t('VOICE.HEARD_IN', { number: cluster.number })}>
          {hours.map((hour) => (
            <HourRow key={hour.hourAssetId} hour={hour} />
          ))}
        </ul>
      ) : null}
      {cluster.appearancesTruncated ? (
        <p className="text-xs text-text-secondary">
          {t('VOICE.MORE_APPEARANCES', {
            count: cluster.appearanceCount - cluster.appearances.length,
          })}
        </p>
      ) : null}
    </li>
  );
}

export interface VoiceSectionProps {
  entityId: string;
}

export function VoiceSection({ entityId }: VoiceSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const { can, hasScope } = usePermission();
  const settings = useVoiceprintSettings();
  const persistent = settings.data?.effective === 'persistent';
  const evidence = useEntityEvidence(entityId);
  const voices = usePersonVoices(entityId, { enabled: persistent });
  const relationships = useEntityRelationships(persistent ? entityId : '');
  const remove = useRemoveVoiceEvidence(entityId);
  const unbind = useUnbindVoice(entityId);

  if (!persistent) return null;
  if (evidence.isLoading || voices.isLoading || relationships.isLoading) return null;
  if (evidence.isError && voices.isError) return null;

  const voice = (evidence.data?.items ?? []).filter(
    (binding) => binding.modality === 'voice' && binding.status === 'active'
  );
  const sources = bySource(voice);
  const clusters = voices.data ?? [];
  const assetSpeakers = assetSpeakersOf(relationships.data ?? []);
  // Empty only when every read answered and none holds anything: a failed read
  // never claims the person has no voice data.
  const empty =
    evidence.isSuccess &&
    voices.isSuccess &&
    relationships.isSuccess &&
    voice.length === 0 &&
    clusters.length === 0 &&
    assetSpeakers.length === 0;
  const hasData = voice.length > 0 || clusters.length > 0;
  const canUnbind = IDENTITY_DECIDE_SCOPES.some((scope) => hasScope(scope));

  const handleRemove = async () => {
    const confirmed = await confirm({
      title: t('VOICE.REMOVE_TITLE'),
      message: t('VOICE.REMOVE_CONFIRM'),
      tone: 'danger',
      confirmLabel: t('VOICE.REMOVE'),
    });
    if (!confirmed) return;
    remove.mutate(undefined, {
      onSuccess: () => toast.success(t('VOICE.REMOVE_SUCCESS')),
      onError: () => toast.error(t('VOICE.REMOVE_ERROR')),
    });
  };

  const handleUnbind = async (globalSpeakerId: string) => {
    const confirmed = await confirm({
      title: t('VOICE.UNBIND_TITLE'),
      message: t('VOICE.UNBIND_CONFIRM'),
      tone: 'danger',
      confirmLabel: t('VOICE.UNBIND'),
    });
    if (!confirmed) return;
    unbind.mutate(globalSpeakerId, {
      onSuccess: () => toast.success(t('VOICE.UNBIND_SUCCESS')),
      onError: () => toast.error(t('VOICE.UNBIND_ERROR')),
    });
  };

  return (
    <section className="space-y-2" aria-labelledby={`voice-${entityId}`}>
      <h2 id={`voice-${entityId}`} className="text-sm font-semibold text-text">
        {t('VOICE.TITLE')}
      </h2>
      <div className={clsx(cardClass, 'space-y-2')}>
        {empty ? (
          <p className="flex items-center gap-2 text-sm text-text">
            <AudioLines aria-hidden className="h-4 w-4 shrink-0 text-text-secondary" />
            {t('VOICE.EMPTY')}
          </p>
        ) : null}
        {clusters.length > 0 ? (
          <>
            <p className="flex items-center gap-2 text-sm text-text">
              <AudioLines aria-hidden className="h-4 w-4 shrink-0 text-text-secondary" />
              {t('VOICE.CLUSTER_COUNT', { count: clusters.length })}
            </p>
            <ul className="space-y-2" aria-label={t('VOICE.CLUSTERS')}>
              {clusters.map((cluster) => (
                <ClusterCard
                  key={cluster.globalSpeakerId}
                  cluster={cluster}
                  canUnbind={canUnbind}
                  onUnbind={(id) => void handleUnbind(id)}
                  unbinding={unbind.isPending}
                />
              ))}
            </ul>
          </>
        ) : null}
        {assetSpeakers.length > 0 ? (
          <>
            <p className="flex items-center gap-2 text-sm text-text">
              <AudioLines aria-hidden className="h-4 w-4 shrink-0 text-text-secondary" />
              {t('VOICE.ASSET_SPEAKER_COUNT', {
                count: new Set(assetSpeakers.map((s) => s.assetId)).size,
              })}
            </p>
            <ul className="space-y-1" aria-label={t('VOICE.ASSET_SPEAKERS')}>
              {assetSpeakers.map((speaker) => (
                <AssetSpeakerRow
                  key={`${speaker.assetId}/${speaker.speakerId}`}
                  speaker={speaker}
                />
              ))}
            </ul>
          </>
        ) : null}
        {voices.isError ? (
          <p className="text-xs text-text-secondary">{t('VOICE.CLUSTERS_ERROR')}</p>
        ) : null}
        {voice.length > 0 ? (
          <p className="flex items-center gap-2 text-sm text-text">
            <AudioLines aria-hidden className="h-4 w-4 shrink-0 text-text-secondary" />
            {t('VOICE.COUNT', { count: voice.length })}
          </p>
        ) : null}
        {sources.length > 0 ? (
          <ul className="space-y-1" aria-label={t('VOICE.SOURCES')}>
            {sources.map((source) => (
              <SourceRow
                key={source.assetId}
                assetId={source.assetId}
                attachedAt={source.attachedAt}
              />
            ))}
          </ul>
        ) : null}
        {hasData && can('update', 'Entity') ? (
          <Button
            variant="secondary"
            size="sm"
            onPress={() => void handleRemove()}
            isDisabled={remove.isPending}
          >
            {t('VOICE.REMOVE')}
          </Button>
        ) : null}
      </div>
    </section>
  );
}
