/**
 * SegmentMetadataTab — all time-bound metadata (timeline metadata model).
 *
 * The organising unit is the NAMESPACE (the lane). One cheap alias-map call
 * lists every lane with its version state; each lane's rows load lazily as a
 * cursor-paged query at the lane's aliased version, shared with the player
 * lanes (same query keys — the tab and the lanes cannot disagree). Display
 * metadata (group, displayName, levels) overlays from the Schema Service's
 * namespace records; the dotted prefix is the fallback.
 *
 * Lanes render under their group headers with coverage bars, version chips
 * (production vs candidate-held), per-level 👁 toggles for lanes with a
 * levels block (keyed `{namespace}:{value}`), and 👁 lane toggles in
 * the store PlayerLanes reads. Prose lanes (transcript, lyrics) render the
 * transcript reader. The lane filter matches lane names; ⌃⌄ all override
 * collapse.
 */

import { Fragment, memo, useEffect, useRef, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import {
  AudioLines,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  FlaskConical,
  History,
  ScanFace,
  Sparkles,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Focusable,
  ToggleButton,
  Tooltip,
} from '@/shared/components/ui/primitives';
import { PanelCollectionRow, PanelSectionToolbar } from '@/shared/components/panel';
import { formatNumber } from '@/shared/utils';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { resolveEntityMarkerColor, resolveMarkerColor } from '@/config/marker-colors';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import {
  FACE_LABELS_MAX_PERSONS,
  useFaceLabels,
  useVoiceLabels,
  VOICE_LABELS_MAX_PERSONS,
} from '@/features/entities';
import { useAsset } from '../../../api/queries';
import { useAssetEntities } from '../../../api/entities';
import {
  resolveLaneAlias,
  segmentsFromPages,
  useNamespaceSegments,
  useMarkerBars,
  type MarkerBar,
  type SegmentAlias,
  type SegmentItem,
} from '../../../api/segments';
import { useNamespaceFieldDisplay } from '../../../api/namespace-catalog';
import { SegmentVersionPanel } from './SegmentVersionPanel';
import { useSegmentSources } from './useSegmentSources';
import { useWorkflowWriter } from '../../../api/writer-label';
import { MarkerEditor, MarkerInspection } from './MarkerEditor';
import { useMarkerEditorSession } from './useMarkerEditorSession';
import { useSegmentEditorGuard } from '../../../context/SegmentEditorGuardContext';
import {
  useAssetDetailActions,
  useCandidateLanes,
  useHiddenLanes,
  useLaneHint,
  useSegmentFocus,
  useSelectedMarker,
  type MarkerSelection,
} from '../../../store/assetDetailStore';
import {
  useDetailPlayerCurrentTime,
  useDetailPlayerDuration,
} from '../../../store/detailPlayerTimeStore';
import { useAssetTimeFormat } from '../../../hooks/useAssetTimeFormat';
import {
  activeTranscriptIndex,
  coverageSpans,
  fmtMs,
  foldBarsIntoLanes,
  isProseLane,
  isTranscriptLane,
  SPEAKER_TURNS_NAMESPACE,
  transcriptSpeakerMode,
  turnForCue,
  turnSpeakerLabel,
  appearanceLabel,
  APPEARANCES_NAMESPACE,
  assetSpeakerParticipants,
  type AssetSpeakerParticipant,
  type SpeakerLabel,
  type SpeakerLabels,
  type TranscriptSpeakerMode,
  itemConfidence,
  itemDetailEntries,
  splitItemDetails,
  type RowDisplay,
  fieldLabel,
  humanizeFieldKey,
  itemProse,
  laneDisplayLabel,
  itemEntityKey,
  itemPrimaryText,
  rowInProgress,
  rowAdBreak,
  rowPart,
  laneChip,
  laneVersions,
  laneCount,
  laneMatches,
  visibilityKey,
  levelLabel,
  levelValues,
  visibleItems,
  type Lane,
} from './segment-model';

export interface SegmentMetadataTabProps {
  assetId: string;
  /** Seek the player to an absolute time in seconds. */
  onSeek?: (seconds: number) => void;
  /** Desktop keeps editing in context; narrow layouts use the focused drawer. */
  editorPlacement?: 'inline' | 'drawer';
}

/** Lane version chip text via i18n (alias state, candidate pending). */
function ChipText({ lane }: { lane: Lane }) {
  const { t } = useI18n(['assets']);
  const chip = laneChip(lane);
  if (chip.alias === 'production') {
    return (
      <>
        {t('DETAIL.SHELL.SEGMENTS.CHIP_PRODUCTION', { version: chip.version })}
        {chip.pendingCandidate != null &&
          ` ${t('DETAIL.SHELL.SEGMENTS.CHIP_PENDING', { version: chip.pendingCandidate })}`}
      </>
    );
  }
  if (chip.alias === 'candidate') {
    return <>{t('DETAIL.SHELL.SEGMENTS.CHIP_CANDIDATE', { version: chip.version })}</>;
  }
  return <>{t('DETAIL.SHELL.SEGMENTS.CHIP_UNPUBLISHED')}</>;
}

/**
 * What vouches for a shown speaker name: "Recognised by voice", "Recognised by face",
 * "Recognised by voice and face", or an "Unverified" chip for a name only
 * heard in the transcript. An icon and text, never colour alone.
 */
function SpeakerMarker({ marker, testId }: { marker: SpeakerLabel['marker']; testId: string }) {
  const { t } = useI18n(['assets']);
  if (marker === 'face' || marker === 'voice_face') {
    return (
      <span
        className="inline-flex flex-shrink-0 items-center gap-0.5 text-[9px] font-medium text-text-tertiary"
        data-testid={`${testId}-${marker === 'face' ? 'face' : 'voice-face'}`}
      >
        {marker === 'voice_face' ? <AudioLines size={10} aria-hidden="true" /> : null}
        <ScanFace size={10} aria-hidden="true" />
        {marker === 'face'
          ? t('DETAIL.SHELL.SEGMENTS.SPEAKER_RECOGNISED_BY_FACE')
          : t('DETAIL.SHELL.SEGMENTS.SPEAKER_RECOGNISED_BY_VOICE_AND_FACE')}
      </span>
    );
  }
  if (marker === 'voice') {
    return (
      <span
        className="inline-flex flex-shrink-0 items-center gap-0.5 text-[9px] font-medium text-text-tertiary"
        data-testid={`${testId}-voice`}
      >
        <AudioLines size={10} aria-hidden="true" />
        {t('DETAIL.SHELL.SEGMENTS.SPEAKER_RECOGNISED_BY_VOICE')}
      </span>
    );
  }
  if (marker === 'unverified') {
    return (
      <Tooltip content={t('DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED_HINT')}>
        <Focusable>
          <span
            tabIndex={0}
            role="note"
            aria-label={`${t('DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED')}: ${t(
              'DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED_HINT'
            )}`}
            className="inline-flex flex-shrink-0 items-center rounded-full bg-warning/15 px-1.5 py-0.5 text-[9px] font-semibold text-warning focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
            data-testid={`${testId}-unverified`}
          >
            {t('DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED')}
          </span>
        </Focusable>
      </Tooltip>
    );
  }
  return null;
}

/** The speaker of each cue, by the reader's speaker mode. */
function cueSpeakers(
  items: readonly SegmentItem[],
  mode: TranscriptSpeakerMode,
  turns: readonly SegmentItem[],
  labels: SpeakerLabels | null,
  numberedLabel: (position: number) => string,
  participants: readonly AssetSpeakerParticipant[]
): Array<SpeakerLabel | null> {
  if (mode === 'none') return items.map(() => null);
  return items.map((item) => {
    const row = mode === 'turns' ? turnForCue(item, turns) : item;
    if (!row) return null;
    const label = turnSpeakerLabel(row, labels, numberedLabel, participants);
    return label.name ? label : null;
  });
}

/**
 * The transcript reader.
 *
 * TWO cues, deliberately different, because they answer different questions:
 * the SELECTED row is the one the reader named (ring — dominant, sticky), and the
 * time-active row is where the playhead currently is (tint — ambient, moves on its
 * own). Before selection existed here the tint was the only mark in the panel, and
 * it disagreed with everything else: measured on a test deployment with the playhead at 00:20,
 * the editor card on 00:10 and the tint on a CANDIDATE row at 00:02. Selection is
 * the authority now, and where a row is both it renders as selected.
 *
 * At each change of speaker a header names who speaks. It is a separator outside the
 * selectable row collection, so keyboard row navigation is unchanged.
 */
function TranscriptReader({
  items,
  currentTimeMs,
  onActivate,
  selectedSegmentId,
  revealSelected,
  afterRow,
  speakerMode,
  turns,
  labels,
  participants,
  speakerColor,
  formatTime,
  display,
}: {
  items: SegmentItem[];
  /** The lane block's display settings, which name each cue's text; undefined while unread. */
  display?: RowDisplay;
  currentTimeMs: number;
  onActivate: (item: SegmentItem) => void;
  selectedSegmentId: string | null;
  revealSelected: boolean;
  afterRow?: (item: SegmentItem) => ReactNode;
  speakerMode: TranscriptSpeakerMode;
  turns: readonly SegmentItem[];
  labels: SpeakerLabels | null;
  /** The asset's interview participants, which name a whole-asset run's diarizer labels. */
  participants: readonly AssetSpeakerParticipant[];
  speakerColor: (colorKey: string | null) => string;
  /** Asset ms → the time shown (wall clock for a live source on a real clock). */
  formatTime: (ms: number) => string;
}) {
  const { t } = useI18n(['assets']);
  const activeIndex = activeTranscriptIndex(items, currentTimeMs);
  const activeSegmentId = activeIndex >= 0 ? items[activeIndex]?.id : null;
  const readerRef = useRef<HTMLDivElement | null>(null);
  const activeRef = useRef<HTMLDivElement | null>(null);
  const speakers = cueSpeakers(
    items,
    speakerMode,
    turns,
    labels,
    (position) => t('DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER', { number: position }),
    participants
  );
  // A header where the speaker differs from the last one shown; a cue with no known
  // speaker neither shows one nor resets it, so a gap in the turns does not repeat a name.
  const headerAt: boolean[] = [];
  let lastSpeaker: string | null = null;
  for (const speaker of speakers) {
    const key = speaker ? `${speaker.colorKey ?? ''}|${speaker.name}` : null;
    headerAt.push(key != null && key !== lastSpeaker);
    if (key != null) lastSpeaker = key;
  }

  // Follow playback only inside the transcript reader. Element.scrollIntoView would
  // also move the outer SidePanel scroller, competing with user selection and every
  // other open lane for control of the right rail.
  useEffect(() => {
    const reader = readerRef.current;
    const active = activeRef.current;
    if (!reader || !activeSegmentId || !active) return;
    const readerRect = reader.getBoundingClientRect();
    const activeRect = active.getBoundingClientRect();
    if (activeRect.top < readerRect.top) {
      reader.scrollTop -= readerRect.top - activeRect.top;
    } else if (activeRect.bottom > readerRect.bottom) {
      reader.scrollTop += activeRect.bottom - readerRect.bottom;
    }
  }, [activeSegmentId]);

  return (
    <div
      ref={readerRef}
      className="mt-1 max-h-72 overflow-y-auto rounded-lg border border-border/60"
      data-testid="transcript-reader"
    >
      <div className="border-b border-border/60 px-2.5 py-1 text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
        {t('DETAIL.SHELL.SEGMENTS.TRANSCRIPT_HINT')}
      </div>
      {items.map((item, index) => {
        const selected = item.id === selectedSegmentId;
        const timeActive = index === activeIndex;
        const text = itemPrimaryText(item, display);
        const speaker = headerAt[index] ? speakers[index] : null;
        return (
          <Fragment key={item.id}>
            {speaker?.name && (
              <div
                role="separator"
                aria-label={t('DETAIL.SHELL.SEGMENTS.SPEAKER_CHANGE', { name: speaker.name })}
                className="flex items-center gap-1.5 px-2.5 pb-0.5 pt-2 text-[10px] font-semibold text-text"
                data-testid="transcript-speaker-header"
                data-speaker={speaker.colorKey ?? undefined}
              >
                <span
                  className="h-2 w-2 flex-shrink-0 rounded-full"
                  style={{ backgroundColor: speakerColor(speaker.colorKey) }}
                  aria-hidden="true"
                />
                <span className="min-w-0 break-words">{speaker.name}</span>
                <SpeakerMarker marker={speaker.marker} testId={`transcript-speaker-${item.id}`} />
              </div>
            )}
            <PanelCollectionRow
              ref={timeActive ? activeRef : undefined}
              onAction={() => onActivate(item)}
              isSelected={selected}
              isActive={timeActive}
              revealOnSelected={selected && revealSelected}
              className="flex w-full items-start gap-2 py-1 text-left text-[11px]"
              data-testid={`segment-row-${item.id}`}
            >
              <button
                type="button"
                onClick={() => onActivate(item)}
                className="rounded-sm font-mono text-[10px] text-primary hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
                aria-label={t('DETAIL.SHELL.LANES.SEEK_TO', {
                  name: text,
                  time: formatTime(item.startMs),
                })}
              >
                {formatTime(item.startMs)}
              </button>
              <span className="min-w-0 flex-1 text-text-secondary">{text}</span>
            </PanelCollectionRow>
            {selected ? afterRow?.(item) : null}
          </Fragment>
        );
      })}
    </div>
  );
}

/** The row's own key for its confidence entry; never a payload field name. */
const CONFIDENCE_ROW_KEY = 'row-confidence';

/** One generic (non-prose) row: primary text, timecode seek, payload details. */
function SegmentRowLine({
  item,
  onActivate,
  selected,
  revealSelected,
  timeActive,
  speakerLane,
  faceLane = false,
  speakerLabel,
  entityColor,
  entityKey,
  formatTime,
  display,
}: {
  item: SegmentItem;
  onActivate: (item: SegmentItem) => void;
  /** This row is the named one. Drives the ring and `aria-current`. */
  selected: boolean;
  /** External player/timeline selections reveal; direct panel clicks preserve scroll. */
  revealSelected: boolean;
  /** This row currently contains the playhead. */
  timeActive: boolean;
  /** Speaker-turn lanes promote the speaker identity to a coloured chip. */
  speakerLane: boolean;
  /** The `appearances.people` lane promotes who is on screen the same way . */
  faceLane?: boolean;
  /** The speaker's name and marker on a speaker-turn lane . */
  speakerLabel?: SpeakerLabel | null;
  /** Per-entity hue, or null when the lane does not colour by entity. */
  entityColor?: string | null;
  /** The entity the hue stands for — the dot's accessible name, and its title. */
  entityKey?: string | null;
  /** Asset ms → the time shown (wall clock for a live source on a real clock). */
  formatTime: (ms: number) => string;
  /**
   * The lane block's display settings: its fields' order and states, and which fields are
   * the row's title and confidence. Undefined while the block is unread.
   */
  display?: RowDisplay;
}) {
  const { t } = useI18n(['assets']);
  const [showMore, setShowMore] = useState(false);
  const spokenText = itemPrimaryText(item, display);
  const defaultPrimary = rowAdBreak(item, display)
    ? t('DETAIL.SHELL.SEGMENTS.ROW_AD_BREAK')
    : spokenText || item.id;
  const part = rowPart(item, display);
  const identityLane = speakerLane || faceLane;
  const speaker = identityLane ? (speakerLabel?.name ?? null) : null;
  const primary = speaker ?? defaultPrimary;
  const confidence = itemConfidence(item, display);
  // The lane block's display settings decide which details the row draws, in what order, and
  // which sit behind its `＋ N more` control. The identity lanes' own keys are `hidden` fields
  // of their blocks. A field holding a job is drawn by that job, never as a detail.
  const split = splitItemDetails(itemDetailEntries(item, display), display);
  const details = showMore ? [...split.shown, ...split.more] : split.shown;
  const moreCount = showMore ? 0 : split.more.length;
  // The `prose` field reads as a paragraph; every other detail is a labelled value.
  // They used to be one ` · `-joined run, so "Type", "People" and the paragraph
  // blurred into a single blob that had to be read left to right to find anything.
  const summary = itemProse(item, display);
  const fields: Array<{ key: string; label: string; value: string; wide: boolean }> = details.map(
    ([key, value]) => ({
      key,
      label: fieldLabel(key, display),
      value,
      // Lists and long text take the full width; short values pair up two to a row.
      wide: value.length > 24 || value.includes(','),
    })
  );
  if (confidence != null) {
    fields.push({
      key: CONFIDENCE_ROW_KEY,
      label: t(
        speakerLane
          ? 'DETAIL.SHELL.SEGMENTS.FIELD_TRANSCRIPTION_CONFIDENCE'
          : 'DETAIL.SHELL.SEGMENTS.FIELD_CONFIDENCE'
      ),
      value: formatNumber(confidence, {
        style: 'percent',
        minimumFractionDigits: 0,
        maximumFractionDigits: 1,
      }),
      wide: false,
    });
  }
  return (
    <PanelCollectionRow
      onAction={() => onActivate(item)}
      isSelected={selected}
      isActive={timeActive}
      revealOnSelected={selected && revealSelected}
      data-testid={`segment-row-${item.id}`}
      className="flex items-start gap-2 py-1.5 text-[11px]"
    >
      {/*
        Per-entity dot. Rendered only when the lane declares `colorBy`
        AND this row carries a value for it — an unidentified face gets no dot
        rather than a hashed colour derived from nothing.

        `role="img"` because `aria-label` on a generic element is not reliably
        exposed; the role always has a name here, since `entityColor` is only
        non-null when `entityKey` is (see the call site). Colour is never the only
        cue: the entity is on the title, the accessible name and `data-entity`.
      */}
      {entityColor && !identityLane && (
        <span
          role="img"
          className="mt-1 h-2 w-2 flex-shrink-0 rounded-full"
          style={{ backgroundColor: entityColor }}
          title={entityKey ?? undefined}
          aria-label={
            entityKey ? t('DETAIL.SHELL.SEGMENTS.ENTITY_DOT', { entity: entityKey }) : undefined
          }
          data-testid={`row-entity-${item.id}`}
          data-entity={entityKey ?? undefined}
        />
      )}
      <div className="min-w-0 flex-1">
        {/*
          `items-start`, not `items-center`: the label below wraps, and centring a
          one-line timecode against a three-line label puts the seek control level
          with the middle of the text it belongs to.
        */}
        <div className="flex items-start gap-2">
          {speaker && (
            <span
              className="inline-flex flex-shrink-0 items-center gap-1 rounded-full border border-border bg-surface px-2 py-0.5 text-[10px] font-semibold text-text"
              style={entityColor ? { borderColor: entityColor } : undefined}
              title={entityKey ?? String(item.payload.speaker ?? '')}
              data-testid={`speaker-chip-${item.id}`}
            >
              {entityColor && (
                <span
                  className="h-2 w-2 rounded-full"
                  style={{ backgroundColor: entityColor }}
                  aria-hidden="true"
                />
              )}
              {speaker}
            </span>
          )}
          {speaker && speakerLabel?.marker && (
            <SpeakerMarker marker={speakerLabel.marker} testId={`speaker-chip-${item.id}`} />
          )}
          {/* Long labels wrap rather than losing payload text. Values may be prose;
            values are not all short — a lyric line, a caption, a long section name.
            `truncate` implies `white-space: nowrap`, so any of those became one
            ellipsised line with the rest unreachable. Wrapping costs row height,
            which this panel can give (it scrolls); truncation costs the content,
            which it cannot. `break-words` additionally handles a single
            unbroken token (a URI, a hash) that no space can wrap.
          */}
          {!speaker && (
            <span className="min-w-0 break-words font-semibold text-text">{primary}</span>
          )}
          {/* One part of an interview an ad break cut. */}
          {part && (
            <span
              className="inline-flex flex-shrink-0 items-center rounded-full bg-[var(--surface-bg)] px-1.5 py-0.5 text-[10px] font-semibold text-text-secondary"
              data-testid={`row-part-${item.id}`}
            >
              {t('DETAIL.SHELL.SEGMENTS.ROW_PART', { number: part.number, count: part.count })}
            </span>
          )}
          {/* A live interview: its end is the head of what has been
            analysed so far, so the timecode below still moves. Opacity pulse only. */}
          {rowInProgress(item, display) && (
            <span
              className="inline-flex flex-shrink-0 items-center gap-1 rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] font-semibold text-primary"
              data-testid={`row-in-progress-${item.id}`}
            >
              <span
                aria-hidden="true"
                className="h-1.5 w-1.5 animate-pulse rounded-full bg-current"
              />
              {t('DETAIL.SHELL.SEGMENTS.ROW_IN_PROGRESS')}
            </span>
          )}
          <button
            type="button"
            onClick={() => onActivate(item)}
            className={clsx(
              'whitespace-nowrap font-mono text-[10px] text-primary',
              'hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary rounded-sm'
            )}
            aria-label={t('DETAIL.SHELL.LANES.SEEK_TO', {
              name: primary,
              time: formatTime(item.startMs),
            })}
          >
            {formatTime(item.startMs)} – {formatTime(item.endMs)}
          </button>
        </div>
        {/* An on-screen face row has no spoken text: its `label` is the stored English
          "Face {n}", which the chip already shows in the user's language. */}
        {speaker && spokenText && !faceLane && (
          <p
            className="mt-1 break-words text-[11px] leading-snug text-text"
            data-testid={`row-primary-text-${item.id}`}
          >
            {spokenText}
          </p>
        )}
        {summary && (
          // Wrapped, never truncated: a summary is a sentence or three, and truncation
          // would hide exactly the part that says what the segment is about.
          <p
            className="mt-0.5 break-words text-[11px] leading-snug text-text-secondary"
            data-testid={`row-summary-${item.id}`}
          >
            {summary}
          </p>
        )}
        {fields.length > 0 && (
          // Same label-over-value pattern as the Files panel's representation details, so a
          // field reads the same wherever the asset page shows one.
          <dl
            className="mt-1 grid grid-cols-2 gap-x-3 gap-y-1"
            data-testid={`row-fields-${item.id}`}
          >
            {fields.map((field) => (
              <div
                key={field.key}
                className={clsx('flex min-w-0 flex-col', field.wide && 'col-span-2')}
                data-field={field.key}
              >
                <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                  {field.label}
                </dt>
                <dd className="break-words text-[11px] text-text-secondary">{field.value}</dd>
              </div>
            ))}
          </dl>
        )}
        {moreCount > 0 && (
          <button
            type="button"
            onClick={() => setShowMore(true)}
            aria-label={t('DETAIL.SHELL.SEGMENTS.ROW_MORE_LABEL', { count: moreCount })}
            data-testid={`row-more-${item.id}`}
            className={clsx(
              'mt-1 rounded-full border border-border bg-surface px-2 py-0.5 text-[9px] font-extrabold text-text',
              'transition-colors duration-150 hover:border-primary/60 hover:text-primary',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            {t('DETAIL.SHELL.SEGMENTS.ROW_MORE', { count: moreCount })}
          </button>
        )}
      </div>
    </PanelCollectionRow>
  );
}

/**
 * Who wrote the lane on screen, on one quiet line: "✨ Ingest video · v5 · Production".
 *
 * Named from the rows the lane already loaded, so it costs no request per lane.
 * The full provenance and lineage of this version (and every other) is on its
 * row in the version history, so the line opens the history at this version.
 */
/** The pipeline behind a run-written lane, by name; the actor until it resolves. */
function LaneRunName({ item, fallback }: { item: SegmentItem; fallback: string }) {
  const writer = useWorkflowWriter({
    executionId: item.executionId,
    createdByRunId: item.createdByRunId,
  });
  const name = writer.pipelineName ?? fallback;
  if (!name) return null;
  return <span className="min-w-0 truncate font-semibold text-text-secondary">{name}</span>;
}

function LaneAttributionLine({
  namespace,
  version,
  alias,
  items,
  resolveUser,
  onOpen,
}: {
  namespace: string;
  version: number | null;
  alias: SegmentAlias | null;
  items: readonly SegmentItem[];
  resolveUser: (id: string) => string;
  onOpen: () => void;
}) {
  const { t } = useI18n(['assets']);
  const sources = useSegmentSources(items, resolveUser);
  const first = sources[0];
  const runItem = sources.find((source) => source.facts.some((fact) => fact.kind === 'run'))?.item;
  if (!first && version == null) return null;
  const actor = first?.facts.find((fact) => fact.kind === 'actor')?.text ?? '';
  const stateLabel =
    alias === 'production'
      ? t('DETAIL.SHELL.METADATA.PROVENANCE_STATE_PRODUCTION')
      : alias === 'candidate'
        ? t('DETAIL.SHELL.METADATA.PROVENANCE_STATE_CANDIDATE')
        : null;

  return (
    <button
      type="button"
      onClick={onOpen}
      title={t('DETAIL.SHELL.METADATA.PROVENANCE_LINE_HINT')}
      className={clsx(
        'group mb-1 flex w-full min-w-0 items-center gap-1.5 rounded-sm px-0.5 text-left',
        'text-[10px] text-text-tertiary transition-colors duration-150 hover:text-text-secondary',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
      data-testid={`lane-provenance-line-${namespace}`}
    >
      {runItem && <Sparkles size={10} aria-hidden="true" className="shrink-0 text-secondary" />}
      {runItem ? (
        <LaneRunName item={runItem} fallback={actor} />
      ) : (
        actor && <span className="min-w-0 truncate font-semibold text-text-secondary">{actor}</span>
      )}
      {version != null && (
        <span className="shrink-0 whitespace-nowrap font-mono">
          {(runItem || actor) && '· '}
          {t('DETAIL.SHELL.SEGMENTS.VERSION_LABEL', { version })}
        </span>
      )}
      {stateLabel && <span className="shrink-0 whitespace-nowrap">· {stateLabel}</span>}
      {sources.length > 1 && (
        <span className="shrink-0 whitespace-nowrap">
          · {t('DETAIL.SHELL.METADATA.PROVENANCE_SOURCES_COUNT', { count: sources.length })}
        </span>
      )}
      <ChevronRight
        size={10}
        aria-hidden="true"
        className="ml-auto shrink-0 opacity-60 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:opacity-100"
      />
    </button>
  );
}

/**
 * One lane: header (name, count, chip, coverage, 👁), optional level toggles,
 * and a complete auto-fetched body.
 *
 * Fetches its rows through the SHARED per-namespace query — the same pages
 * the player lane reads. Fetching is eager (first page) so the coverage bar
 * and the player lanes paint without expanding the group.
 */
function LaneBlock({
  assetId,
  lane,
  bars,
  open,
  onToggleOpen,
  onOpenHistory,
  currentTimeMs,
  durationMs,
  onSeek,
  editingSelection,
  onEditorRemoved,
  renderSelectedDetail,
  speakerTurnsLane,
}: {
  assetId: string;
  lane: Lane;
  /**
   * The asset's `audio.speaker-turns` lane, or null. A transcript takes its speakers from it,
   * and its colour spec, so a speaker has one colour in the reader and on the turns lane.
   */
  speakerTurnsLane: Lane | null;
  bars: readonly MarkerBar[];
  open: boolean;
  onToggleOpen: () => void;
  /** Open the version history, landing on `focus` with its provenance expanded. */
  onOpenHistory: (focus?: { version: number | null; alias: SegmentAlias | null }) => void;
  currentTimeMs: number;
  durationMs: number;
  onSeek?: (seconds: number) => void;
  editingSelection: MarkerSelection | null;
  onEditorRemoved: () => void;
  renderSelectedDetail: (item: SegmentItem, bar: MarkerBar) => ReactNode;
}) {
  const { t } = useI18n(['assets']);
  const hiddenLanes = useHiddenLanes();
  const candidateLanes = useCandidateLanes();
  const { toggleLane, toggleCandidateLane, setMarkerSelection } = useAssetDetailActions();
  const { requestTransition } = useSegmentEditorGuard();
  const selectedMarker = useSelectedMarker(assetId);
  const laneHint = useLaneHint();
  const segmentFocus = useSegmentFocus();
  // Name-first provenance. One cached users lookup backs every lane; a caller
  // without the users-listing permission degrades to the raw id, never an error.
  const { resolveUser } = useUserLabels();
  const markerPalette = useMarkerPalette();

  const namespace = lane.namespace;
  // Candidate is opt-in, and the opt-in is SHARED with the marker bars, so the
  // tab and the player can never show different aliases for one lane.
  const candidateEnabled = candidateLanes.includes(namespace);
  const aliasState = resolveLaneAlias(laneVersions(lane), candidateEnabled);
  const alias = aliasState.alias;
  const activeBar = bars.find((bar) => bar.namespace === namespace && bar.alias === alias) ?? null;
  const provisional = alias != null && aliasState.provisional;
  const candidateAvailable =
    alias != null ? aliasState.candidateAvailable : aliasState.reason === 'candidate-not-enabled';
  // Speakers. A transcript reads the turns lane when the asset has
  // one; otherwise a transcript with no media timeline loads whole, so its single-run check
  // is made on every row. A live transcript (with a timeline) never shows its own labels.
  const { data: asset } = useAsset(assetId, { enabled: !!assetId });
  const formatTime = useAssetTimeFormat(assetId, fmtMs);
  const transcript = isTranscriptLane(namespace);
  const hasTurnsLane = transcript && speakerTurnsLane != null;
  const hasMediaTimeline = asset?.mediaTimeline != null;
  const { data, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } =
    useNamespaceSegments(assetId, namespace, alias, {
      autoFetchAll: transcript && !hasTurnsLane && asset !== undefined && !hasMediaTimeline,
    });
  const items = segmentsFromPages(data);
  const laneName = laneDisplayLabel(namespace, lane.label);
  const speakerLane = /(^|[.])speaker[-_.]?turns?$/i.test(namespace);
  const fieldDisplay = useNamespaceFieldDisplay(namespace);
  const appearancesLane = namespace === APPEARANCES_NAMESPACE;
  // The reader always reads the turns lane at `production`; it shares the query cache with
  // the turns lane's own section only while that section reads `production` too.
  const { data: turnsData } = useNamespaceSegments(assetId, SPEAKER_TURNS_NAMESPACE, 'production', {
    autoFetchAll: true,
    enabled: hasTurnsLane,
  });
  const turns = hasTurnsLane ? segmentsFromPages(turnsData) : [];
  const speakerRows = speakerLane ? items : turns;
  const speakerMode = transcript
    ? transcriptSpeakerMode({
        hasTurnsLane,
        hasMediaTimeline,
        items,
        fullyLoaded: data !== undefined && !hasNextPage,
      })
    : 'none';
  // One labels read per asset: who each hour speaker is now. Only rows that carry an
  // identity need it; a lane of diarizer labels alone does not.
  const labelPersonIds = [
    ...new Set(
      speakerRows
        .map((row) => row.payload.personId)
        .filter((id): id is string => typeof id === 'string' && id.trim() !== '')
    ),
  ]
    .sort()
    .slice(0, VOICE_LABELS_MAX_PERSONS);
  const needsLabels = speakerRows.some(
    (row) => row.payload.personId || row.payload.speakerAssignmentId || row.payload.globalSpeakerId
  );
  const { data: labelsData } = useVoiceLabels(assetId, labelPersonIds, {
    enabled: (speakerLane || speakerMode === 'turns') && needsLabels,
  });
  // One face labels read when a row's person came from a face (the
  // turn's marker, and whether face matching is still on) or the lane is who is on screen.
  const faceSourcedTurns = speakerRows.some((row) =>
    ['face_match', 'voice_face_match'].includes(String(row.payload.nameSource ?? ''))
  );
  const facePersonIds = appearancesLane
    ? [
        ...new Set(
          items
            .map((row) => row.payload.personId)
            .filter((id): id is string => typeof id === 'string' && id.trim() !== '')
        ),
      ]
        .sort()
        .slice(0, FACE_LABELS_MAX_PERSONS)
    : [];
  const { data: faceLabelsData } = useFaceLabels(assetId, facePersonIds, {
    enabled: appearancesLane || ((speakerLane || speakerMode === 'turns') && faceSourcedTurns),
  });
  const labels: SpeakerLabels | null = labelsData
    ? { ...labelsData, faceMatching: faceLabelsData?.faceMatching }
    : null;
  // Who the asset's interviews say each diarizer label is. The same cached read the
  // Entities tab makes; only a lane that shows speakers asks for it.
  const showsSpeakers = speakerLane || speakerMode === 'turns';
  const { groups: entityGroups } = useAssetEntities(showsSpeakers ? assetId : undefined);
  const participants = assetSpeakerParticipants(
    entityGroups.find((group) => group.relationshipType === 'has-participant')?.links ?? []
  );

  // Both inputs are SERVER-resolved now, through the same bars projection the
  // player reads — so a lane's dot here and its bar there cannot disagree. This
  // used to walk `markerTokenForNamespace` client-side with the record's `color`
  // as an override, which was the second copy of the colour rule (Gap B).
  const color = resolveMarkerColor(
    { colorOverride: lane.colorOverride, colorToken: lane.colorToken, colorHue: lane.colorHue },
    markerPalette
  );
  const laneHidden = hiddenLanes.includes(namespace);
  const prose = isProseLane(namespace);
  const levels = lane.levels;
  const shown = visibleItems(items, namespace, levels, hiddenLanes);
  const activeIndex = activeTranscriptIndex(shown, currentTimeMs);
  const count = laneCount(lane, alias);

  // The bar these rows belong to — the server's own id, taken from whichever
  // alias the lane is currently read through so the row and the marker bar
  // cannot name different things.
  const barId = (alias === 'candidate' ? lane.candidate?.barId : lane.production?.barId) ?? null;
  /** This lane's selected row, or null. Scoped so one lane cannot mark another's. */
  const selectedSegmentId =
    barId && selectedMarker?.barId === barId ? selectedMarker.segmentId : null;
  const revealSelected = selectedMarker?.origin !== 'panel';

  /**
   * Rows in THIS lane overlapping the deep-linked asset segment. Only the
   * hinted lane selects — overlap in other lanes is descriptive, not what the link
   * named — and only the first overlapping row becomes THE selection; the rest are
   * marked so a reader can see how far the linked extent reaches. Half-open on the
   * derived milliseconds, the same test the resolver applies.
   */
  const linkedHere = Boolean(segmentFocus) && laneHint === namespace;
  // A plain derivation (the React Compiler memoises it): the overlap test over one page of
  // rows is far cheaper than the render it feeds.
  const overlappingLinked = new Set<string>();
  if (linkedHere && segmentFocus && segmentFocus.startMs != null) {
    const start = segmentFocus.startMs;
    const end = segmentFocus.endMs;
    for (const row of items) {
      const overlaps =
        end == null
          ? row.startMs <= start && start < row.endMs
          : row.startMs < end && start < row.endMs;
      if (overlaps) overlappingLinked.add(row.id);
    }
  }
  // Select the first overlapping row ONCE per link, when the rows have loaded. Keyed on
  // the link's refKey so a later manual selection is not overridden, and on barId so a
  // candidate opt-in re-targets the right bar.
  const linkedSelectionKey = linkedHere && segmentFocus ? `${segmentFocus.refKey}:${barId}` : null;
  const appliedLinkRef = useRef<string | null>(null);
  useEffect(() => {
    if (!linkedSelectionKey || !barId || overlappingLinked.size === 0) return;
    if (appliedLinkRef.current === linkedSelectionKey) return;
    const first = items.find((row) => overlappingLinked.has(row.id));
    if (!first) return;
    appliedLinkRef.current = linkedSelectionKey;
    setMarkerSelection({
      assetId,
      barId,
      segmentId: first.id,
      origin: 'player',
      startMs: first.startMs,
    });
  }, [linkedSelectionKey, barId, overlappingLinked, items, setMarkerSelection, assetId]);
  const editorInLane = editingSelection?.barId === barId;
  const guardedTransition = (removesEditor: boolean, transition: () => void) => {
    if (removesEditor && editingSelection) {
      void requestTransition(() => {
        onEditorRemoved();
        transition();
      });
      return;
    }
    transition();
  };

  /**
   * Activating a row seeks AND names it, which is the whole point.
   *
   * Selecting was previously the canvas's job alone, so clicking a row moved the
   * playhead and left every other surface saying something else — measured on
   * a test deployment as the playhead on one segment, the editor card on a second and the
   * only highlighted row on a third. One writer, one selection.
   *
   * SETS rather than toggles, unlike the canvas: a list row that deselected itself
   * on a second click would be a surprising way to lose the editor, and the row is
   * often clicked twice simply to re-seek after playback has moved on.
   */
  const activateRow = (item: SegmentItem) => {
    const sameSelection = selectedMarker?.barId === barId && selectedMarker.segmentId === item.id;
    if (sameSelection) {
      onSeek?.(item.startMs / 1000);
      return;
    }
    if (!barId) {
      onSeek?.(item.startMs / 1000);
      return;
    }
    guardedTransition(true, () => {
      onSeek?.(item.startMs / 1000);
      setMarkerSelection({
        assetId,
        barId,
        segmentId: item.id,
        startMs: item.startMs,
        origin: 'panel',
      });
    });
  };

  return (
    <div className="mb-2" data-testid={`segment-lane-${namespace}`}>
      {/* Lane header — chevron discloses; 👁 toggles the lane (never collapses) */}
      <div className="flex items-center gap-2 py-1">
        <button
          type="button"
          onClick={() => guardedTransition(open && editorInLane, onToggleOpen)}
          aria-expanded={open}
          className={clsx(
            'flex min-w-0 flex-1 items-center gap-2 overflow-hidden text-left',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
          )}
        >
          <span
            className="h-2 w-2 flex-shrink-0 rounded-full"
            style={{ backgroundColor: color }}
            aria-hidden="true"
          />
          {/*
            `truncate` with a small floor, so the LANE NAME is what gives way when
            the row is tight — but never all the way to nothing. Something has to
            give: the version chip beside this button is `whitespace-nowrap
            flex-shrink-0`, and with a long chip ("v2 · candidate v14 pending") the
            button's own content no longer fits. It used to overflow instead — the
            coverage bar escaped this container by ~81px and painted straight
            through the chip's text, striking out the one place the tab reports a
            pending draft.

            The floor is safe only because this button now clips: a min-width with
            no `overflow-hidden` above it is exactly what caused the original
            overlap. Order of sacrifice is deliberate — the coverage fingerprint
            collapses first, then the name ellipsizes, and the chip never moves.
          */}
          <span
            className="min-w-[3.5rem] truncate text-xs font-bold text-text"
            title={t('DETAIL.SHELL.SEGMENTS.LANE_TITLE', { name: laneName, namespace })}
          >
            {laneName}
          </span>
          {/*
            A visible candidate MUST say so. The whole point of making candidate
            opt-in is that a draft never silently reads as approved, and that only
            holds if the opted-in state is labelled.
          */}
          {provisional && (
            <span
              className="flex-shrink-0 rounded-sm bg-warning/15 px-1 text-[9px] font-bold uppercase tracking-wide text-warning"
              title={t('DETAIL.SHELL.SEGMENTS.PROVISIONAL_TITLE')}
              data-testid={`provisional-${namespace}`}
            >
              {t('DETAIL.SHELL.SEGMENTS.PROVISIONAL')}
            </span>
          )}
          <span className="flex-shrink-0 text-[10px] text-text-tertiary">{count}</span>
          {/*
            Coverage micro-bar — the lane's fingerprint.

            `min-w-0` so it collapses instead of forcing this row wider than it is.
            It used to hold `min-w-9`, which the flex layout honoured by letting the
            bar overflow its own parent and overlap the version chip. A fingerprint
            that has shrunk to nothing is a cosmetic loss; one drawn across the
            lane's version text is misinformation.
          */}
          <span className="relative mx-1 h-1 min-w-0 flex-1 overflow-hidden rounded-full bg-surface">
            {coverageSpans(shown, durationMs).map((span, index) => (
              <span
                key={index}
                className="absolute bottom-0 top-0 rounded-full opacity-95"
                style={{
                  left: `${span.leftPct}%`,
                  width: `${span.widthPct}%`,
                  backgroundColor: color,
                }}
                aria-hidden="true"
              />
            ))}
          </span>
          <ChevronDown
            size={11}
            aria-hidden="true"
            className={clsx(
              'flex-shrink-0 text-text-tertiary transition-transform duration-150',
              !open && '-rotate-90'
            )}
          />
        </button>
        {/*
          The version chip is the way INTO the version plane, so it is its own
          control rather than text inside the disclosure button: a lane showing
          "candidate v5 pending" has to be actionable, or the chip is a dead end.
        */}
        <button
          type="button"
          onClick={() => onOpenHistory({ version: activeBar?.version ?? null, alias })}
          aria-label={t('DETAIL.SHELL.SEGMENTS.OPEN_HISTORY', {
            lane: laneName,
          })}
          className={clsx(
            'inline-flex flex-shrink-0 items-center gap-1 whitespace-nowrap rounded-sm font-mono text-[9px] text-text-tertiary',
            'hover:text-text hover:underline',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
          data-testid={`lane-history-${namespace}`}
        >
          <History size={9} aria-hidden="true" className="shrink-0" />
          <ChipText lane={lane} />
        </button>
        {/*
          Candidate opt-in. Only offered when a candidate actually exists, and it
          shares `candidateLanes` with the marker bars, so enabling it here also
          reveals the candidate bar on the player.
        */}
        {candidateAvailable && (
          <ToggleButton
            isSelected={candidateEnabled}
            onChange={() => guardedTransition(editorInLane, () => toggleCandidateLane(namespace))}
            size="sm"
            aria-label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_CANDIDATE', {
              lane: laneName,
            })}
            className={clsx(
              'h-6 min-w-0 flex-shrink-0 border-0 bg-transparent px-1',
              candidateEnabled ? 'text-warning' : 'text-text-tertiary hover:text-text'
            )}
            data-testid={`candidate-toggle-${namespace}`}
          >
            <FlaskConical size={13} aria-hidden="true" />
          </ToggleButton>
        )}
        {/* Visibility is toggle state, so it is a ToggleButton — RAC owns the
            pressed semantics and the keyboard/focus behavior. */}
        <ToggleButton
          isSelected={!laneHidden}
          onChange={(selected) =>
            guardedTransition(!selected && editorInLane, () => toggleLane(namespace))
          }
          size="sm"
          aria-label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_LANE', { lane: lane.label })}
          className="h-6 min-w-0 flex-shrink-0 border-0 bg-transparent px-1 text-text-tertiary hover:text-text"
          data-testid={`eye-${namespace}`}
        >
          {laneHidden ? (
            <EyeOff size={13} aria-hidden="true" />
          ) : (
            <Eye size={13} aria-hidden="true" />
          )}
        </ToggleButton>
      </div>

      {/* Level toggles — visibility keyed {namespace}:{value} */}
      {levels && (
        <div className="mb-1 flex flex-wrap items-center gap-1 pl-4">
          {levelValues(levels, items).map((value) => {
            const key = visibilityKey(namespace, value);
            const hidden = hiddenLanes.includes(key);
            return (
              <ToggleButton
                key={value}
                isSelected={!hidden}
                onChange={(selected) =>
                  guardedTransition(!selected && editorInLane, () => toggleLane(key))
                }
                size="sm"
                aria-label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_LEVEL', {
                  level: levelLabel(levels, value),
                })}
                className={clsx(
                  'h-5 min-w-0 gap-1 rounded-full px-2 text-[9px]',
                  hidden ? 'text-text-tertiary line-through' : 'text-text-secondary'
                )}
                data-testid={`level-${key}`}
              >
                {hidden ? (
                  <EyeOff size={9} aria-hidden="true" />
                ) : (
                  <Eye size={9} aria-hidden="true" />
                )}
                {levelLabel(levels, value)}
              </ToggleButton>
            );
          })}
        </div>
      )}

      {/* Who wrote this lane; its full provenance is on the version's history row. */}
      {open && (
        <LaneAttributionLine
          namespace={namespace}
          version={activeBar?.version ?? null}
          alias={alias}
          items={shown}
          resolveUser={resolveUser}
          onOpen={() => onOpenHistory({ version: activeBar?.version ?? null, alias })}
        />
      )}

      {/* Body */}
      {open && prose && (
        <TranscriptReader
          items={shown}
          currentTimeMs={currentTimeMs}
          onActivate={activateRow}
          selectedSegmentId={selectedSegmentId}
          revealSelected={revealSelected}
          afterRow={(item) => (activeBar ? renderSelectedDetail(item, activeBar) : null)}
          speakerMode={speakerMode}
          turns={turns}
          labels={labels}
          participants={participants}
          formatTime={formatTime}
          display={fieldDisplay}
          speakerColor={(colorKey) =>
            resolveEntityMarkerColor(
              {
                colorOverride: (speakerTurnsLane ?? lane).colorOverride,
                colorToken: (speakerTurnsLane ?? lane).colorToken,
              },
              markerPalette,
              colorKey
            )
          }
        />
      )}
      {open && !prose && (
        <div className="flex flex-col">
          {shown.map((item, index) => {
            // The hue is keyed on the ENTITY, not the marker, so the same
            // person reads the same slot on every row and in every lane sharing
            // this token — with nothing stored per marker.
            const declaredEntityKey = itemEntityKey(item, lane.colorBy);
            // A speaker keeps one colour for its person, else its global voice, else its
            // hour speaker, the same key the transcript reader's headers use.
            // An on-screen face keeps one colour for its person, else its global face,
            // else its hour face, and is named in the user's language ("Face 3").
            const speakerLabel = speakerLane
              ? turnSpeakerLabel(
                  item,
                  labels,
                  (position) => t('DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER', { number: position }),
                  participants
                )
              : appearancesLane
                ? appearanceLabel(item, faceLabelsData ?? null, (number) =>
                    t('DETAIL.SHELL.SEGMENTS.FACE_UNNAMED', { number })
                  )
                : null;
            const speakerKey = speakerLane
              ? (speakerLabel?.colorKey ??
                (String(item.payload.speaker ?? item.payload.speakerId ?? '').trim() || null))
              : appearancesLane
                ? (speakerLabel?.colorKey ?? null)
                : null;
            const entityKey = speakerLane || appearancesLane ? speakerKey : declaredEntityKey;
            const selected = item.id === selectedSegmentId;
            return (
              <Fragment key={item.id}>
                <SegmentRowLine
                  item={item}
                  onActivate={activateRow}
                  selected={selected}
                  revealSelected={revealSelected}
                  timeActive={index === activeIndex}
                  speakerLane={speakerLane}
                  faceLane={appearancesLane}
                  speakerLabel={speakerLabel}
                  entityKey={entityKey}
                  formatTime={formatTime}
                  display={fieldDisplay}
                  entityColor={
                    entityKey
                      ? resolveEntityMarkerColor(
                          { colorOverride: lane.colorOverride, colorToken: lane.colorToken },
                          markerPalette,
                          entityKey
                        )
                      : null
                  }
                />
                {selected && activeBar ? renderSelectedDetail(item, activeBar) : null}
              </Fragment>
            );
          })}
        </div>
      )}
      {open && isFetchNextPageError ? (
        <div className="mt-1 flex items-center gap-2 text-[10px] text-danger" role="alert">
          <span>{t('DETAIL.SHELL.SEGMENTS.LOAD_FAILED')}</span>
          <button
            type="button"
            onClick={() => void fetchNextPage()}
            className="rounded-sm font-semibold underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            {t('DETAIL.SHELL.SEGMENTS.RETRY')}
          </button>
        </div>
      ) : (
        open &&
        (hasNextPage || isFetchingNextPage) && (
          <p className="mt-1 text-[10px] text-text-tertiary" role="status">
            {t('DETAIL.SHELL.SEGMENTS.LOADING_ALL')}
          </p>
        )
      )}
    </div>
  );
}

/**
 * The bulk 👁: shows "hidden" only when EVERY lane it covers is hidden, and a press
 * hides them all, or shows them all when they already are.
 */
function VisibilityToggle({
  hidden,
  onChange,
  label,
  testId,
}: {
  hidden: boolean;
  onChange: (hide: boolean) => void;
  label: string;
  testId: string;
}) {
  return (
    <ToggleButton
      isSelected={!hidden}
      onChange={() => onChange(!hidden)}
      size="sm"
      aria-label={label}
      className="h-6 min-w-0 flex-shrink-0 border-0 bg-transparent px-1 text-text-tertiary hover:text-text"
      data-testid={testId}
    >
      {hidden ? <EyeOff size={13} aria-hidden="true" /> : <Eye size={13} aria-hidden="true" />}
    </ToggleButton>
  );
}

export const SegmentMetadataTab = memo(function SegmentMetadataTab({
  assetId,
  onSeek,
  editorPlacement = 'inline',
}: SegmentMetadataTabProps) {
  const { t } = useI18n(['assets']);
  const [query, setQuery] = useState('');
  const [groupFilter, setGroupFilter] = useState<string>('all');
  const [forcedOpen, setForcedOpen] = useState<boolean | null>(null);
  const [openLanes, setOpenLanes] = useState<Record<string, boolean>>({});
  /**
   * The lane whose version history is open (`null` → panel closed), the version
   * to land on with its provenance expanded, and the alias the lane was showing
   * (whose rows supply that version's segment sources).
   */
  const [history, setHistory] = useState<{
    namespace: string;
    version: number | null;
    alias: SegmentAlias | null;
  } | null>(null);
  const historyLane = history?.namespace ?? null;
  /** Editing is explicit and independent from inspection selection. */
  const [editingSelection, setEditingSelection] = useState<MarkerSelection | null>(null);
  const editorSession = useMarkerEditorSession();
  const { requestTransition } = useSegmentEditorGuard();

  // ONE lane source. The tab used to read the alias map AND make its own Schema
  // Service call for display records, then group and order them itself; the player
  // read this projection. Two derivations of one lane list is what let them drift.
  const { data: bars = [], isLoading, isError } = useMarkerBars(assetId);
  // The marker a click selected in the PLAYER. Asset-scoped by the selector, so a
  // selection from the previous asset cannot open an editor here.
  const selectedMarker = useSelectedMarker(assetId);
  const activeEditingSelection =
    editingSelection &&
    selectedMarker?.barId === editingSelection.barId &&
    selectedMarker.segmentId === editingSelection.segmentId
      ? editingSelection
      : null;
  const activeEditingBar = activeEditingSelection
    ? (bars.find((bar) => bar.id === activeEditingSelection.barId) ?? null)
    : null;
  const discardActiveEditor = () => {
    editorSession.reset();
    setEditingSelection(null);
  };
  const hiddenLanes = useHiddenLanes();
  const { setLanesHidden } = useAssetDetailActions();
  // Playback time from the shared detail time store (not the Zustand player
  // state — the ticking position deliberately bypasses React store updates).
  const currentTimeMs = useDetailPlayerCurrentTime() * 1000;
  const durationMs = useDetailPlayerDuration() * 1000;

  /**
   * The lane holding the current selection, if any.
   *
   * Resolved from the bar list rather than by parsing `barId`, whose derivation the
   * projection documents as opaque to the client.
   */
  const selectedBarId = selectedMarker?.barId ?? null;
  const selectedNamespace = selectedBarId
    ? (bars.find((bar) => bar.id === selectedBarId)?.namespace ?? null)
    : null;
  const laneHint = useLaneHint();

  const searching = query.trim().length > 0;
  const allGroups = foldBarsIntoLanes(bars);
  // Bulk 👁 — every lane on the asset (toolbar) or every lane in a group (group
  // header). Keyed on the same namespace keys the per-lane eye writes, so the player's
  // bars follow and a lane toggled on its own afterwards still works.
  const allNamespaces = allGroups.flatMap((group) => group.lanes.map((lane) => lane.namespace));
  const allHidden = (namespaces: string[]) =>
    namespaces.length > 0 && namespaces.every((ns) => hiddenLanes.includes(ns));
  const laneTotal = allGroups.reduce((n, group) => n + group.lanes.length, 0);
  const speakerTurnsLane =
    allGroups
      .flatMap((group) => group.lanes)
      .find((lane) => lane.namespace === SPEAKER_TURNS_NAMESPACE) ?? null;
  // The lane filter matches lane NAMES (display name or namespace). Rows are
  // cursor-paged per lane, so a text search over them could only ever search
  // the loaded pages — a filter that silently misses data it has not fetched
  // would be worse than one that is explicit about matching names.
  const groups = allGroups
    .map((group) => ({
      ...group,
      lanes: group.lanes.filter((lane) => laneMatches(lane, [], query)),
    }))
    .filter(
      (group) => group.lanes.length > 0 && (groupFilter === 'all' || group.group === groupFilter)
    );

  const isOpen = (namespace: string): boolean => {
    if (searching) return true; // matching lanes auto-expand
    // A per-lane choice made AFTER ⌃⌄ all wins over it — otherwise the
    // override would pin every lane and make each header a dead control.
    const own = openLanes[namespace];
    if (own != null) return own;
    // The lane holding the selection reveals itself.
    //
    // A selection can arrive from the CANVAS, where the reader never touched this
    // panel — and lanes are collapsed by default, so the row they just clicked was
    // not merely unhighlighted, it was not rendered: the panel showed an editor card
    // for a row nobody could see.
    //
    // DERIVED rather than written into `openLanes` by an effect. Writing state
    // synchronously from an effect triggers cascading renders (and the lint rule
    // that says so), and this reads better anyway: the explicit per-lane choice
    // above still wins, so collapsing the selected lane keeps it collapsed instead
    // of fighting an effect that would reopen it.
    if (namespace === selectedNamespace) return true;
    // A deep link's lane hint opens that lane, the same way a selection does.
    if (laneHint != null && namespace === laneHint) return true;
    if (forcedOpen != null) return forcedOpen;
    return false; // collapsed by default
  };

  /**
   * Toggle one lane. Recorded per-lane so it overrides a standing ⌃⌄ all,
   * which is what makes the header clickable again after "collapse all".
   */
  const toggleLaneOpen = (namespace: string) => {
    setOpenLanes((prev) => ({ ...prev, [namespace]: !isOpen(namespace) }));
  };

  /** Collapse/expand all — clears per-lane state so the override applies to every lane. */
  const setAllOpen = (open: boolean) => {
    const transition = () => {
      setForcedOpen(open);
      setOpenLanes({});
    };
    if (!open && activeEditingSelection) {
      void requestTransition(() => {
        discardActiveEditor();
        transition();
      });
      return;
    }
    transition();
  };

  const renderSelectedDetail = (item: SegmentItem, bar: MarkerBar) => {
    if (!selectedMarker) return null;
    const editing =
      activeEditingSelection?.barId === selectedMarker.barId &&
      activeEditingSelection.segmentId === selectedMarker.segmentId;
    const closeEditor = () => {
      const row = document.querySelector<HTMLElement>(
        '[data-panel-scroll-container] [data-panel-collection-row][data-selected]'
      );
      const scroller = row?.closest<HTMLElement>('[data-panel-scroll-container]');
      const top = row?.getBoundingClientRect().top;
      discardActiveEditor();
      requestAnimationFrame(() => {
        if (row && scroller && top != null) {
          scroller.scrollTop += row.getBoundingClientRect().top - top;
        }
        document.querySelector<HTMLElement>('[data-testid="marker-edit-open"]')?.focus();
      });
    };
    const editor =
      editing && activeEditingSelection ? (
        <MarkerEditor
          assetId={assetId}
          selection={activeEditingSelection}
          bar={bar}
          row={item}
          onClose={closeEditor}
          onOpenDiff={(namespace) => setHistory({ namespace, version: null, alias: null })}
          session={editorSession}
        />
      ) : null;

    return (
      <div data-testid={`segment-detail-${item.id}`}>
        <MarkerInspection
          bar={bar}
          selection={selectedMarker}
          onEdit={() => {
            editorSession.reset();
            setEditingSelection(selectedMarker);
          }}
        />
        {editorPlacement === 'inline' ? editor : null}
        {editorPlacement === 'drawer' && editing ? (
          <Dialog
            isOpen
            onClose={() => void requestTransition(closeEditor)}
            placement="right"
            size="md"
            aria-label={t('DETAIL.SHELL.SEGMENTS.EDIT_DRAWER_LABEL', { lane: bar.label })}
            className="p-3"
          >
            {editor}
          </Dialog>
        ) : null}
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-3 pb-2">
      <PanelSectionToolbar
        query={query}
        onQueryChange={setQuery}
        filterPlaceholder={t('DETAIL.SHELL.SEGMENTS.SEARCH_PLACEHOLDER')}
        onCollapseAll={() => setAllOpen(false)}
        onExpandAll={() => setAllOpen(true)}
        // The toolbar prepends the All chip, so pass only the real groups.
        chips={allGroups.map((group) => ({
          id: group.group,
          label: humanizeFieldKey(group.group),
        }))}
        activeChip={groupFilter}
        onChipChange={(nextGroup) => {
          const transition = () => setGroupFilter(nextGroup);
          const hidesEditor =
            activeEditingBar != null && nextGroup !== 'all' && nextGroup !== activeEditingBar.group;
          if (hidesEditor) {
            void requestTransition(() => {
              discardActiveEditor();
              transition();
            });
          } else {
            transition();
          }
        }}
        chipGroupLabel={t('DETAIL.SHELL.SEGMENTS.CHIP_GROUP_LABEL')}
        allChipLabel={t('DETAIL.SHELL.SEGMENTS.ALL')}
      >
        {/* Lane count — was its own header row above the toolbar. */}
        <span className="text-[11px] font-bold text-text-tertiary">
          {t('DETAIL.SHELL.SEGMENTS.LANES_SUMMARY', { count: laneTotal })}
        </span>
        {allNamespaces.length > 0 ? (
          <VisibilityToggle
            hidden={allHidden(allNamespaces)}
            onChange={(hide) => {
              const transition = () => setLanesHidden(allNamespaces, hide);
              if (hide && activeEditingSelection) {
                void requestTransition(() => {
                  discardActiveEditor();
                  transition();
                });
              } else {
                transition();
              }
            }}
            label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_ALL_LANES')}
            testId="eye-all-lanes"
          />
        ) : null}
      </PanelSectionToolbar>

      {isLoading && <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
      {isError && (
        <p className="p-2 text-sm text-danger" data-testid="segments-error">
          {t('DETAIL.SHELL.SEGMENTS.LOAD_FAILED')}
        </p>
      )}
      {!isLoading && !isError && laneTotal === 0 && (
        <p className="p-2 text-sm text-text-tertiary" data-testid="segments-empty">
          {t('DETAIL.SHELL.SEGMENTS.NO_SEGMENTS')}
        </p>
      )}
      {/*
        A filter that matches nothing renders an explicit state, not an empty
        void under a header still claiming "N lanes" — with the way out.
        (Name-level matches only: a payload-text match keeps its lane visible
        inside the group even when this counter reads zero.)
      */}
      {!isLoading && !isError && laneTotal > 0 && groups.length === 0 && (
        <div className="flex flex-col items-start gap-1 p-2" data-testid="segments-no-matches">
          <p className="text-sm text-text-tertiary">{t('DETAIL.SHELL.SEGMENTS.NO_MATCHES')}</p>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => {
              setQuery('');
              setGroupFilter('all');
            }}
            className="h-6 min-w-0 px-1.5 text-[11px]"
          >
            {t('DETAIL.SHELL.SEGMENTS.CLEAR_FILTERS')}
          </Button>
        </div>
      )}

      {/* Groups → lanes */}
      {groups.map((group) => (
        <section key={group.group} data-testid={`segment-group-${group.group}`}>
          <div
            className={clsx(
              'mb-1.5 flex items-center gap-2 rounded-lg border border-border bg-surface/60',
              'px-2.5 py-1.5 text-[10px] font-extrabold uppercase tracking-widest text-text-secondary'
            )}
          >
            <span className="min-w-0 flex-1 truncate">{humanizeFieldKey(group.group)}</span>
            <VisibilityToggle
              hidden={allHidden(group.lanes.map((lane) => lane.namespace))}
              onChange={(hide) => {
                const namespaces = group.lanes.map((lane) => lane.namespace);
                const transition = () => setLanesHidden(namespaces, hide);
                if (hide && activeEditingBar?.group === group.group) {
                  void requestTransition(() => {
                    discardActiveEditor();
                    transition();
                  });
                } else {
                  transition();
                }
              }}
              label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_GROUP', {
                group: humanizeFieldKey(group.group),
              })}
              testId={`eye-group-${group.group}`}
            />
          </div>
          {group.lanes.map((lane) => (
            <LaneBlock
              key={lane.namespace}
              assetId={assetId}
              lane={lane}
              bars={bars}
              open={isOpen(lane.namespace)}
              onToggleOpen={() => toggleLaneOpen(lane.namespace)}
              onOpenHistory={(focus) =>
                setHistory({
                  namespace: lane.namespace,
                  version: focus?.version ?? null,
                  alias: focus?.alias ?? null,
                })
              }
              currentTimeMs={currentTimeMs}
              durationMs={durationMs}
              onSeek={onSeek}
              editingSelection={activeEditingSelection}
              onEditorRemoved={discardActiveEditor}
              renderSelectedDetail={renderSelectedDetail}
              speakerTurnsLane={speakerTurnsLane}
            />
          ))}
        </section>
      ))}

      {/*
        The version plane. Mounted once for the whole tab rather than per
        lane so only one history query is ever live, and it reads the lane list
        already loaded here for its display name.
      */}
      <SegmentVersionPanel
        assetId={assetId}
        namespace={historyLane}
        laneName={
          historyLane
            ? allGroups
                .flatMap((group) => group.lanes)
                .filter((lane) => lane.namespace === historyLane)
                .map((lane) => lane.label)[0]
            : undefined
        }
        otherLanes={allGroups
          .flatMap((group) => group.lanes)
          .filter((lane) => lane.namespace !== historyLane)
          .map((lane) => ({ namespace: lane.namespace, label: lane.label }))}
        focusVersion={history?.version ?? null}
        displayedAlias={history?.alias ?? null}
        onClose={() => setHistory(null)}
      />
    </div>
  );
});
