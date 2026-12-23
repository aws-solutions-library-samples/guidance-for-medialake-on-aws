/**
 * Pure helpers for the Segment Metadata tab — the timeline metadata model.
 *
 * The organising unit is the NAMESPACE (the lane), and the lane list comes from
 * ONE source: the server's marker-bar projection. Label, group, ordering, colour
 * token and the levels block are all decided there, which is the whole point —
 * the tab and the player cannot disagree about a lane because neither of them
 * derives it.
 *
 * This used to join the alias map with a CLIENT-side Schema Service read
 * (`useSegmentNamespaceCatalog`) and do its own grouping, ordering, label
 * humanising and colour-token walk. That is what let the two surfaces drift: two
 * copies of a grouping rule, two copies of a colour fallback, two copies of an
 * alias rule, each free to change alone. Deleting the client copies is a follow-up.
 *
 * What is still computed HERE, and why: the alias a lane READS through depends on
 * the user's candidate opt-in, which is client state. So the server emits one bar
 * per (namespace, alias) and this folds the pair back into one row per lane —
 * the tab shows a lane once, with a chip describing both states.
 */

import type { MarkerBar, SegmentAlias, SegmentItem } from '../../../api/segments';
import type { LaneLevels, NamespaceFieldDisplay } from '../../../api/namespace-catalog';
import { edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import { rawSpeaker, readFace, readSpeakerTurn } from './identity-lanes';
import { formatFieldValue, formatItemLabel } from '@/shared/utils/fieldValue';
import type { FieldJob } from '@/features/schema/jobs';
import { splitForDisplay } from '../asset-metadata/metadata-model';

/**
 * Lanes whose cues read as continuous prose, so the lane body renders as a
 * transcript reader instead of a timecoded row list.
 *
 * Keyed on the NAMESPACE. `audio` as a whole cannot stand in for "is a
 * transcript" — it also carries `audio.speaker-turns`, which is diarization
 * boundaries with no words in them and would render as an empty reader.
 */
/*
 * `audio.lyrics` is the lane the lyrics producer actually writes. It is listed
 * ALONGSIDE `audio.music.lyrics` rather than replacing it: the latter was the
 * originally-proposed namespace, withdrawn when the lyric segment schema was
 * seeded as `audio.lyrics`, but it still ships as an importable template, so a
 * tenant can have segments under either.
 *
 * Missing `audio.lyrics` here was not a cosmetic gap. A prose lane renders in the
 * transcript reader, which wraps; every other lane renders as timecoded rows whose
 * label is single-line. So lyrics — the one lane guaranteed to hold sentences —
 * silently got the renderer that cannot show a sentence, and a 267-character cue
 * displayed as one ellipsised line.
 */
const PROSE_LANE_PREFIXES = ['audio.transcript', 'audio.lyrics', 'audio.music.lyrics'];

export function isProseLane(namespace: string): boolean {
  return PROSE_LANE_PREFIXES.some(
    (prefix) => namespace === prefix || namespace.startsWith(`${prefix}.`)
  );
}

// Grouping + ordering (record overlay wins; dotted prefix is the fallback)

/**
 * One rendered lane: the server's bar(s) for a namespace, folded.
 *
 * A lane can have a production bar, a candidate bar, or both. Display fields are
 * identical across the pair (they come from the namespace record), so they are
 * lifted once here rather than being read off whichever bar happens to be handy.
 */
export interface Lane {
  namespace: string;
  /** SHARED 👁 key, server-supplied. Alias-free — see `visibilityKey`. */
  visibilityKey: string;
  /** Server-resolved. No client humanising fallback. */
  label: string;
  group: string;
  colorToken: string;
  /** Hue within the token (a producer lane's shade of its kind), or null. */
  colorHue: number | null;
  colorOverride: string | null;
  levels: LaneLevels | null;
  /** The payload field naming the entity a row is about, or null. */
  colorBy: string | null;
  /** The production state, when the lane has one. */
  production: { version: number; markerCount: number; barId: string } | null;
  /** A DISTINCT candidate, when one exists. Never equal to production. */
  candidate: { version: number; markerCount: number; barId: string } | null;
  /** Whether this caller may edit the lane, and where. */
  editable: boolean;
  editEndpoint: string | null;
  editableFields: string[];
}

/**
 * The two version numbers `resolveLaneAlias` needs, lifted off a folded lane.
 *
 * Keeps the alias rule reading from ONE shape whichever source produced the lane.
 */
export function laneVersions(lane: Lane): { production: number | null; candidate: number | null } {
  return {
    production: lane.production?.version ?? null,
    candidate: lane.candidate?.version ?? null,
  };
}

/** One group of lanes — a section header in the tab. */
export interface LaneGroup {
  group: string;
  lanes: Lane[];
}

const UNORDERED = Number.MAX_SAFE_INTEGER;

/**
 * Fold the bar list into grouped lanes, PRESERVING the server's order.
 *
 * No sorting here on purpose. The projection already orders by
 * `(groupOrder, group, order, namespace, alias)` so that the player's mount
 * budget and this list agree by construction; re-sorting client-side would be a
 * second ordering rule free to disagree with the first, which is exactly what
 * this replaced.
 */
export function foldBarsIntoLanes(bars: readonly MarkerBar[]): LaneGroup[] {
  const byNamespace = new Map<string, Lane>();
  const order: string[] = [];

  for (const bar of bars) {
    let lane = byNamespace.get(bar.namespace);
    if (!lane) {
      lane = {
        namespace: bar.namespace,
        visibilityKey: bar.visibilityKey,
        label: bar.label,
        group: bar.group,
        colorToken: bar.colorToken,
        colorHue: bar.colorHue ?? null,
        colorOverride: bar.colorOverride ?? null,
        levels: (bar.levels as LaneLevels | null) ?? null,
        colorBy: bar.colorBy ?? null,
        production: null,
        candidate: null,
        editable: false,
        editEndpoint: null,
        editableFields: [],
      };
      byNamespace.set(bar.namespace, lane);
      order.push(bar.namespace);
    }
    // `barId` is carried through rather than rebuilt from `namespace:alias`: the
    // projection documents its bar id as OPAQUE to the client precisely so the
    // derivation can change without breaking a deployed client, and a row that
    // wants to name its marker bar (selection) needs the server's answer, not a
    // second copy of the rule.
    const state = { version: bar.version, markerCount: bar.markerCount, barId: bar.id };
    if (bar.alias === 'production') lane.production = state;
    else lane.candidate = state;
    // Editability is per (namespace, alias); a lane is editable if EITHER of its
    // bars is, and the endpoint is the same for every lane on the asset.
    if (bar.editable) {
      lane.editable = true;
      lane.editEndpoint = bar.editEndpoint ?? null;
      lane.editableFields = bar.editableFields;
    }
  }

  const groups: LaneGroup[] = [];
  for (const namespace of order) {
    const lane = byNamespace.get(namespace)!;
    const last = groups[groups.length - 1];
    if (last && last.group === lane.group) last.lanes.push(lane);
    else groups.push({ group: lane.group, lanes: [lane] });
  }
  return groups;
}

// Version chip: which alias the lane reads through, and what's pending

/** The lane's version chip: what is live, and whether a candidate waits. */
export interface LaneChip {
  /** The alias the lane is read through — null when nothing is committed. */
  alias: 'production' | 'candidate' | null;
  version: number | null;
  /** A candidate newer than production exists (gated write awaiting promote). */
  pendingCandidate: number | null;
}

export function laneChip(lane: Lane): LaneChip {
  if (lane.production) {
    return {
      alias: 'production',
      version: lane.production.version,
      // `candidate` is already guaranteed distinct from production by the
      // projection (`_alias_states` suppresses an equal one), so no re-check here.
      pendingCandidate: lane.candidate?.version ?? null,
    };
  }
  if (lane.candidate) {
    return { alias: 'candidate', version: lane.candidate.version, pendingCandidate: null };
  }
  return { alias: null, version: null, pendingCandidate: null };
}

/**
 * The row count behind the alias the lane is read through.
 *
 * Takes the alias rather than re-deriving it: the lane's alias depends on the
 * user's candidate opt-in, and a count computed from a different rule than the
 * body it labels is how a header says "12" over 40 rows.
 */
export function laneCount(lane: Lane, alias: SegmentAlias | null): number {
  if (alias === 'production') return lane.production?.markerCount ?? 0;
  if (alias === 'candidate') return lane.candidate?.markerCount ?? 0;
  return 0;
}

// Levels — per-level visibility keyed `{namespace}:{value}`

/**
 * The SHARED visibility key for a lane, or for one level of a split lane.
 *
 * This is the single key space for 👁 state (`hiddenLanes`), used by the Segment
 * Metadata tab and sent by the server as a marker bar's `visibilityKey`. Keeping
 * one space is what makes a toggle in either surface move the other.
 *
 * Format is unchanged from the `levelKey` it replaces, so persisted `hiddenLanes`
 * values keep working — the change is in who else agrees on it, not in the string.
 *
 * Alias-free on purpose: production and candidate are one lane in two states and
 * share a toggle. The alias axis lives in the store's `candidateLanes`.
 */
export function visibilityKey(namespace: string, level?: string | null): string {
  return level != null && level !== '' ? `${namespace}:${level}` : namespace;
}

/**
 * The level values to offer as toggles: the record's declared `values` in
 * their declared order, extended by any values actually present in the
 * loaded items (data the declaration did not anticipate stays visible).
 */
export function levelValues(levels: LaneLevels, items: SegmentItem[]): string[] {
  const declared = [...(levels.values ?? [])]
    .sort((a, b) => (a.order ?? UNORDERED) - (b.order ?? UNORDERED))
    .map((entry) => entry.value);
  const seen = new Set(declared);
  for (const item of items) {
    const value = item.payload[levels.field];
    if (typeof value === 'string' && value && !seen.has(value)) {
      seen.add(value);
      declared.push(value);
    }
  }
  return declared;
}

/** The display label for one level value (declared label, else the value). */
export function levelLabel(levels: LaneLevels, value: string): string {
  return levels.values?.find((entry) => entry.value === value)?.label?.trim() || value;
}

/** An item's level value under a levels block (null = unleveled). */
export function itemLevel(levels: LaneLevels, item: SegmentItem): string | null {
  const value = item.payload[levels.field];
  return typeof value === 'string' && value ? value : null;
}

/**
 * The entity a row is about, under the lane's `colorBy` declaration.
 *
 * Reads the declared payload field, which for the seeded namespaces is an id
 * (`personId`, `speaker`) rather than a name — an id is the right key precisely
 * because two people can share a display name, and a colour keyed on the name
 * would merge them.
 *
 * Numbers are accepted and stringified: a `speaker` field is legitimately
 * `0`/`1`/`2` on some diarization outputs, and refusing those would leave the
 * commonest speaker lane uncoloured.
 */
export function itemEntityKey(item: SegmentItem, colorBy: string | null): string | null {
  if (!colorBy) return null;
  const value = item.payload?.[colorBy];
  if (typeof value === 'string') return value.trim() || null;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
}

/**
 * Filter a lane's items by level visibility. Items without a level value are
 * always visible (hiding them would make un-leveled data unreachable).
 */
export function visibleItems(
  items: SegmentItem[],
  namespace: string,
  levels: LaneLevels | null | undefined,
  hiddenKeys: string[]
): SegmentItem[] {
  if (!levels) return items;
  return items.filter((item) => {
    const level = itemLevel(levels, item);
    return level == null || !hiddenKeys.includes(visibilityKey(namespace, level));
  });
}

// Payload presentation — generic over the bound schema's own field names

/**
 * The segment's own start and end. Not a field of any lane block, so it is the one payload
 * key the row code names: it is never a title, a chip source or a detail.
 */
const SEGMENT_TIME_KEY = 'timerange';

/**
 * What a row needs from its lane block: the order and states of its named fields, the
 * unnamed-keys pick, the field holding each job and each field's catalog type, format and
 * label. `undefined` means the block is unread (loading, no `schemas:read`, no block): every
 * value is drawn in payload order, nothing is hidden and no job is held, so no chip draws.
 */
export type RowDisplay = NamespaceFieldDisplay;

/**
 * The value contracts of the three jobs that read a value (design 3.3). They are constants of
 * the job, like `timerange` is of the segment, and are not field names: a lane whose writer
 * says `running` instead of `live` gets no chip until its writer changes.
 */
const PROGRESS_LIVE = 'live';
const ROW_KIND_AD_BREAK = 'ad_break';
const MIN_PART_RANGES = 2;

/** The payload value of the field a block gives `job`, or `undefined` when no field holds it. */
function jobValue(item: SegmentItem, display: RowDisplay | undefined, job: FieldJob): unknown {
  const field = display?.jobs.get(job);
  return field === undefined ? undefined : item.payload[field];
}

/** Whether `key` holds any job in the lane's block: the row draws it itself, not as a detail. */
function holdsJob(display: RowDisplay | undefined, key: string): boolean {
  if (!display) return false;
  for (const field of display.jobs.values()) if (field === key) return true;
  return false;
}

/**
 * Whether the row is an analysis still running. The lane's `progress` field reads `live`
 * while it runs (the live-hour pipeline writes `final` once it settles). Shown as an "In
 * progress" chip on the row and in the asset header, not as a field of the details.
 */
export function rowInProgress(item: SegmentItem, display?: RowDisplay): boolean {
  return jobValue(item, display, 'progress') === PROGRESS_LIVE;
}

/**
 * Whether the row is an ad break the live analysis found: its `row_kind` field reads
 * `ad_break`. Its title is the writer's English, so the row shows a translated name instead.
 */
export function rowAdBreak(item: SegmentItem, display?: RowDisplay): boolean {
  return jobValue(item, display, 'row_kind') === ROW_KIND_AD_BREAK;
}

/**
 * Which part of an interview the row is, when an ad break cut it: `part_number` is the
 * 1-based part and `part_ranges` lists every part's range. `null` for a whole interview, and
 * when either job is not held.
 */
export function rowPart(
  item: SegmentItem,
  display?: RowDisplay
): { number: number; count: number } | null {
  const number = jobValue(item, display, 'part_number');
  const ranges = jobValue(item, display, 'part_ranges');
  if (typeof number !== 'number' || !Array.isArray(ranges) || ranges.length < MIN_PART_RANGES) {
    return null;
  }
  return { number, count: ranges.length };
}

const isText = (value: unknown): value is string =>
  typeof value === 'string' && value.trim() !== '';

/**
 * The payload key a row takes its title from: the field holding the `title` job when that
 * value is a non-empty text, else the first shown text value that holds no other job. "Shown"
 * is the block's `card` state, in the block's order; with the block unread it is payload
 * order. `null` when nothing is text.
 */
export function itemTitleKey(item: SegmentItem, display?: RowDisplay): string | null {
  const { payload } = item;
  const titleField = display?.jobs.get('title');
  if (titleField && isText(payload[titleField])) return titleField;
  const candidates =
    display && display.order.length > 0
      ? display.order.filter((name) => display.showOf(name) === 'card')
      : Object.keys(payload);
  for (const key of candidates) {
    if (key === SEGMENT_TIME_KEY || holdsJob(display, key)) continue;
    if (isText(payload[key])) return key;
  }
  return null;
}

/** The item's primary text: its title (see {@link itemTitleKey}), or `''`. */
export function itemPrimaryText(item: SegmentItem, display?: RowDisplay): string {
  const key = itemTitleKey(item, display);
  return key === null ? '' : (item.payload[key] as string);
}

/**
 * The value of the field the lane block gives the `title` job, when it is a non-empty text.
 * Unlike {@link itemTitleKey} it never falls back to the first shown text: a marker is named
 * by the lane's own title or by nothing.
 */
export function itemTitle(item: SegmentItem, display?: RowDisplay): string | undefined {
  const value = jobValue(item, display, 'title');
  return isText(value) ? value : undefined;
}

/** The item's confidence: the `confidence` field's value when it is a finite number. */
export function itemConfidence(item: SegmentItem, display?: RowDisplay): number | null {
  const value = jobValue(item, display, 'confidence');
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** The item's paragraph: the `prose` field's value when it is a non-empty text, else `null`. */
export function itemProse(item: SegmentItem, display?: RowDisplay): string | null {
  const value = jobValue(item, display, 'prose');
  return isText(value) ? value.trim() : null;
}

/**
 * A field's label on a row, the marker editor and the cards: its catalog display name in the
 * user's language (the default name when the language has none), else a humanized key for a
 * key the block does not name.
 */
export function fieldLabel(key: string, display?: RowDisplay): string {
  return display?.labels.get(key)?.displayName ?? humanizeFieldKey(key);
}

/** `storyType` -> "Story type", `story_type` -> "Story type". */
export function humanizeFieldKey(key: string): string {
  const words = key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .trim()
    .toLowerCase();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

/** Prefer the governed label, but never expose a dotted namespace as the visible lane name. */
export function laneDisplayLabel(namespace: string, label: string): string {
  const candidate = label.trim();
  if (candidate && candidate !== namespace && !candidate.includes('.')) return candidate;
  const parts = namespace.split('.');
  return humanizeFieldKey(parts[parts.length - 1] || namespace);
}

/** Resolve common speaker payload shapes and humanize diarizer ids such as SPEAKER_00. */
export function speakerDisplayName(
  item: SegmentItem,
  numberedLabel: (position: number) => string
): string | null {
  const { speakerName } = readSpeakerTurn(item);
  if (speakerName) return speakerName;

  const raw = rawSpeaker(item);
  if (typeof raw === 'number' && Number.isFinite(raw)) return numberedLabel(raw + 1);
  if (typeof raw !== 'string' || !raw.trim()) return null;
  const trimmed = raw.trim();
  // A live window's diarizer label (`w03_spk_1`) names a voice inside one window only; the
  // same person is a different label in the next window, so it is never shown.
  if (/^w\d+_spk_\d+$/i.test(trimmed)) return null;
  const diarizer = /^spk_(\d+)$/i.exec(trimmed);
  if (diarizer) return numberedLabel(Number(diarizer[1]) + 1);
  // An hour speaker (`H3`, `H_3`) and a global speaker (`vs_12`) are already 1-based.
  const hour = /^H_?(\d+)$/.exec(trimmed);
  if (hour) return numberedLabel(Number(hour[1]));
  const global = /^vs_(\d+)$/.exec(trimmed);
  if (global) return numberedLabel(Number(global[1]));
  const match = /^speaker[_\s-]?(\d+)$/i.exec(trimmed);
  if (match) return numberedLabel(Number(match[1]) + 1);
  return /\s/.test(trimmed) ? trimmed : humanizeFieldKey(trimmed);
}

// Speakers on transcripts and speaker-turn rows

/** The `audio.speaker-turns` lane, the source of a transcript's speakers when present. */
export const SPEAKER_TURNS_NAMESPACE = 'audio.speaker-turns';

/** Whether the lane is a transcript (lyrics are prose too, but have no speakers). */
export function isTranscriptLane(namespace: string): boolean {
  return namespace === 'audio.transcript' || namespace.startsWith('audio.transcript.');
}

/** One hour speaker as the voice registry knows it now (`GET entities/voices/labels`). */
export interface SpeakerLabelEntry {
  status: string;
  globalSpeakerId?: string | null;
  number?: number | null;
  personId?: string | null;
  personName?: string | null;
}

/** One person a turn row names: `active`, `deleted` or `erased`. */
export interface SpeakerLabelPerson {
  status: string;
  name?: string | null;
  resolvedId?: string | null;
}

/** The labels read: hour speakers keyed `"{speakerAssignmentId}/{speaker}"`, and persons. */
export interface SpeakerLabels {
  voiceMatching: boolean;
  speakers: Record<string, SpeakerLabelEntry>;
  persons: Record<string, SpeakerLabelPerson>;
  /**
   * Whether the tenant's face switch is `persistent` (`GET entities/faces/labels`). Absent
   * while that read is loading or failed: then a face-derived person is shown as stored.
   */
  faceMatching?: boolean;
}

/**
 * How a speaker (or an on-screen face) is shown: its name, what vouches for it, and the key
 * its colour hashes. `voice` = recognised by voice; `face` = recognised by face;
 * `voice_face` = voice and face agree; `unverified` = a name heard in the transcript only.
 */
export interface SpeakerLabel {
  name: string | null;
  marker: 'voice' | 'face' | 'voice_face' | 'unverified' | null;
  colorKey: string | null;
}

/** The marker a row's `nameSource` earns. */
function sourceMarker(nameSource: string | null): SpeakerLabel['marker'] {
  if (nameSource === 'voice_match') return 'voice';
  if (nameSource === 'face_match' || nameSource === 'collection_match') return 'face';
  if (nameSource === 'voice_face_match') return 'voice_face';
  return null;
}

/** Where a transcript's speakers come from: the turns lane, its own rows, or nowhere. */
export type TranscriptSpeakerMode = 'turns' | 'payload' | 'none';

/**
 * Only a transcript known to come from ONE run may show its own `speaker` labels: a live
 * transcript is written window by window, and each window's diarizer numbers voices afresh.
 * An asset with a media timeline (a live source or a live hour) reads only its live tail,
 * whose first window would pass any single-run check, so it never qualifies; and the check
 * waits for the last page, because the first page of a many-run transcript can be one run.
 */
export function transcriptSpeakerMode({
  hasTurnsLane,
  hasMediaTimeline,
  items,
  fullyLoaded,
}: {
  hasTurnsLane: boolean;
  hasMediaTimeline: boolean;
  items: readonly SegmentItem[];
  fullyLoaded: boolean;
}): TranscriptSpeakerMode {
  if (hasTurnsLane) return 'turns';
  if (hasMediaTimeline || !fullyLoaded || items.length === 0) return 'none';
  const run = items[0]?.createdByRunId?.trim();
  if (!run) return 'none';
  return items.every((item) => item.createdByRunId?.trim() === run) ? 'payload' : 'none';
}

/** The turn row overlapping a transcript cue the most, or null when none overlaps. */
export function turnForCue(
  cue: Pick<SegmentItem, 'startMs' | 'endMs'>,
  turns: readonly SegmentItem[]
): SegmentItem | null {
  let best: SegmentItem | null = null;
  let bestOverlap = 0;
  for (const turn of turns) {
    const overlap = Math.min(cue.endMs, turn.endMs) - Math.max(cue.startMs, turn.startMs);
    if (overlap > bestOverlap) {
      best = turn;
      bestOverlap = overlap;
    }
  }
  return best;
}

/**
 * The name, marker and colour key of a speaker-turn row (or a single-run transcript cue),
 * first match wins:
 *
 * 1. the row's voice cluster bound to a person (labels read), only when the row has no
 *    person of its own or that person came by voice: a card or a reviewer wins for its hour;
 * 2. the row's person, by its current name;
 * 3. a spoken name (`transcript_inference`), marked unverified;
 * 4. another stored name;
 * 5. the global speaker number (`vs_{n}`), following merges through the labels read;
 * 6-7. the hour speaker or a single-run diarizer label, through {@link speakerDisplayName}.
 *
 * A voice-derived person is ignored once its voice data is deleted or voice matching is
 * off, a face-derived one (`face_match`) once face matching is off, and one named by voice
 * and face (`voice_face_match`) when either is; a deleted or erased person is ignored.
 * Without labels (loading or failed) the row's own fields decide (rules 3-7).
 */
export function turnSpeakerLabel(
  row: SegmentItem,
  labels: SpeakerLabels | null | undefined,
  numberedLabel: (position: number) => string,
  participants?: readonly AssetSpeakerParticipant[] | null
): SpeakerLabel {
  const {
    speaker,
    assignment,
    nameSource,
    speakerName,
    personId: ownPersonId,
    globalSpeakerId: storedGlobalSpeakerId,
  } = readSpeakerTurn(row);
  const entry =
    labels && assignment && speaker ? labels.speakers[`${assignment}/${speaker}`] : null;
  const voiceRemoved = Boolean(labels && (!labels.voiceMatching || entry?.status === 'deleted'));
  // A face-derived person goes the same way once face matching is off
  // (the face data was removed with the switch); one named by voice AND face needs both.
  const faceRemoved = Boolean(labels && labels.faceMatching === false);

  let personId = ownPersonId;
  if (personId && nameSource === 'voice_match' && voiceRemoved) personId = null;
  if (personId && nameSource === 'face_match' && faceRemoved) personId = null;
  if (personId && nameSource === 'voice_face_match' && (voiceRemoved || faceRemoved)) {
    personId = null;
  }
  const person = personId && labels ? labels.persons[personId] : null;
  if (person && person.status !== 'active') personId = null;

  const activeEntry = entry?.status === 'active' ? entry : null;
  const globalSpeakerId =
    activeEntry?.globalSpeakerId ?? (entry?.status === 'deleted' ? null : storedGlobalSpeakerId);
  const fallbackKey = globalSpeakerId ?? speaker;

  if (
    labels?.voiceMatching &&
    activeEntry?.personId &&
    activeEntry.personName &&
    (!personId || nameSource === 'voice_match')
  ) {
    return { name: activeEntry.personName, marker: 'voice', colorKey: activeEntry.personId };
  }
  if (personId && person?.status === 'active' && person.name) {
    return {
      name: person.name,
      marker: sourceMarker(nameSource),
      colorKey: person.resolvedId ?? personId,
    };
  }
  const colorKey = personId ?? fallbackKey;
  if (speakerName) {
    return {
      name: speakerName,
      marker: nameSource === 'transcript_inference' ? 'unverified' : null,
      colorKey,
    };
  }
  const globalNumber =
    activeEntry?.number && activeEntry.number > 0
      ? activeEntry.number
      : Number(/^vs_(\d+)$/.exec(globalSpeakerId ?? '')?.[1] ?? NaN);
  if (globalSpeakerId && Number.isFinite(globalNumber) && globalNumber > 0) {
    return { name: numberedLabel(globalNumber), marker: null, colorKey };
  }
  // Rule 5b: a diarizer label the asset's interviews resolved to a person. A whole-asset
  // (VoD) run writes its turns once, before the interviews are extracted, so the turn rows
  // carry only `SPEAKER_NN`; the person is on the asset's `has-participant` edge, keyed by
  // the same label.
  const participant = speaker ? participantForTurn(row, speaker, participants) : null;
  if (participant) {
    return { name: participant.name, marker: null, colorKey: participant.personId };
  }
  // Rules 6-7: the hour speaker, a single-run diarizer label, or a name another producer
  // stores under a different field.
  const name = speakerDisplayName(row, numberedLabel);
  return { name, marker: null, colorKey: name ? colorKey : null };
}

// On-screen people

/** The lane of who is on screen: one row per contiguous on-screen interval of a face. */
export const APPEARANCES_NAMESPACE = 'appearances.people';

/** One hour face as the face-cluster registry knows it now (`GET entities/faces/labels`). */
export interface FaceLabelEntry {
  status: string;
  globalFaceId?: string | null;
  number?: number | null;
  personId?: string | null;
  personName?: string | null;
}

/** The face labels read: hour faces keyed `"{faceAssignmentId}/{hourFaceId}"`, and persons. */
export interface FaceLabelSet {
  faceMatching: boolean;
  faces: Record<string, FaceLabelEntry>;
  persons: Record<string, SpeakerLabelPerson>;
}

/** Name sources whose person came from the face (and so goes when the face data does). */
const FACE_DERIVED_SOURCES = new Set(['collection_match', 'voice_face_match', 'face_match']);

/**
 * The name, marker and colour key of an `appearances.people` row, first match wins:
 *
 * 1. the row's face cluster bound to a person now (labels read), when the row has no person of
 *    its own or its person came from the face: a reviewer or a card wins for its hour;
 * 2. the row's person, by its current name;
 * 3. the unnamed global face's number now (`Face {n}`), following merges, else the stored
 *    global id's number, else the hour face (`Face F3`), through `faceLabel`. The stored
 *    English `label` is never shown, so the lane reads in the user's language.
 *
 * A face-derived person is ignored once face matching is off or the face's registry data is
 * deleted; a deleted or erased person is ignored. Without labels the row's own fields decide.
 */
export function appearanceLabel(
  row: SegmentItem,
  labels: FaceLabelSet | null | undefined,
  faceLabel: (number: string) => string
): SpeakerLabel {
  const {
    assignment,
    face,
    nameSource,
    personId: ownPersonId,
    globalFaceId: storedGlobalFaceId,
  } = readFace(row);
  const entry = labels && assignment && face ? labels.faces[`${assignment}/${face}`] : null;
  const faceRemoved = Boolean(labels && (!labels.faceMatching || entry?.status === 'deleted'));

  let personId = ownPersonId;
  if (personId && nameSource && FACE_DERIVED_SOURCES.has(nameSource) && faceRemoved) {
    personId = null;
  }
  const person = personId && labels ? labels.persons[personId] : null;
  if (person && person.status !== 'active') personId = null;

  const activeEntry = entry?.status === 'active' && labels?.faceMatching ? entry : null;
  const globalFaceId = activeEntry?.globalFaceId ?? (faceRemoved ? null : storedGlobalFaceId);
  if (
    activeEntry?.personId &&
    activeEntry.personName &&
    (!personId || (nameSource !== null && FACE_DERIVED_SOURCES.has(nameSource)))
  ) {
    return { name: activeEntry.personName, marker: 'face', colorKey: activeEntry.personId };
  }
  if (personId && person?.status === 'active' && person.name) {
    return {
      name: person.name,
      marker: sourceMarker(nameSource),
      colorKey: person.resolvedId ?? personId,
    };
  }
  const colorKey = personId ?? globalFaceId ?? face;
  const number =
    activeEntry?.number && activeEntry.number > 0
      ? String(activeEntry.number)
      : (/^fc_(\d+)$/.exec(globalFaceId ?? '')?.[1] ?? null);
  if (number) return { name: faceLabel(number), marker: null, colorKey };
  if (face) return { name: faceLabel(face), marker: null, colorKey };
  return { name: null, marker: null, colorKey: null };
}

/** A person an asset's interview resolved a diarizer label to (`has-participant` edge). */
export interface AssetSpeakerParticipant {
  speakerId: string;
  personId: string;
  name: string;
  /** The edge's range on the asset, when it has one. */
  startMs: number | null;
  endMs: number | null;
}

/**
 * The asset's speaker participants, from its `has-participant` links.
 *
 * Only active persons with a name and a `speakerId` count: a link without a diarizer label
 * cannot be matched to a turn, and a deleted person must not name anyone.
 */
export function assetSpeakerParticipants(
  links: ReadonlyArray<{
    entityId: string;
    name?: string | null;
    relationshipType: string;
    entityStatus?: string | null;
    attributes: Record<string, unknown>;
  }>
): AssetSpeakerParticipant[] {
  const out: AssetSpeakerParticipant[] = [];
  for (const link of links) {
    if (link.relationshipType !== 'has-participant') continue;
    if (link.entityStatus && link.entityStatus !== 'active') continue;
    const speakerId = link.attributes.speakerId;
    const name = link.name?.trim();
    if (typeof speakerId !== 'string' || !speakerId.trim() || !name) continue;
    const start = edgeTimeToSeconds(link.attributes.startTime);
    const end = edgeTimeToSeconds(link.attributes.endTime);
    out.push({
      speakerId: speakerId.trim(),
      personId: link.entityId,
      name,
      startMs: start === null ? null : Math.round(start * 1000),
      endMs: end === null ? null : Math.round(end * 1000),
    });
  }
  return out;
}

/**
 * The person a turn's diarizer label belongs to.
 *
 * The participant whose edge range holds the turn's start wins. Outside every interview a
 * whole-run label (`SPEAKER_05`) still names one voice, so it resolves when every edge with
 * that label names the same person; when two persons share a label (a re-diarized asset, a
 * mistaken extraction) nothing is guessed.
 */
export function participantForTurn(
  row: Pick<SegmentItem, 'startMs'>,
  speaker: string,
  participants: readonly AssetSpeakerParticipant[] | null | undefined
): AssetSpeakerParticipant | null {
  if (!participants || participants.length === 0) return null;
  const same = participants.filter((p) => p.speakerId === speaker);
  if (same.length === 0) return null;
  const inside = same.find(
    (p) =>
      p.startMs !== null && p.endMs !== null && row.startMs >= p.startMs && row.startMs < p.endMs
  );
  if (inside) return inside;
  // Outside every interview only a whole-run diarizer label (`SPEAKER_05`) still names one
  // voice; a live window's label (`w03_spk_1`) is reused by a different voice next window.
  if (!/^speaker[_\s-]?\d+$/i.test(speaker)) return null;
  const persons = new Set(same.map((p) => p.personId));
  return persons.size === 1 ? same[0] : null;
}

/**
 * Secondary payload entries as `[fieldName, displayValue]` (schema field names), in payload
 * order. The block's order and states are applied by {@link splitItemDetails}.
 *
 * A field holding a job is not repeated here, nor is the title when it fell back to the first
 * shown text. A number, boolean or date is formatted from the field's catalog type and unit. A value of a field whose catalog type is `enum` shows its
 * underscores as spaces (`programme_frame`); free text is shown as written.
 *
 * Arrays of scalars render as a comma-separated list, so `keywords` and `people` appear
 * rather than being silently dropped. Empty strings and empty lists are omitted: "Locations:"
 * with nothing after it is noise, not information.
 */
export function itemDetailEntries(
  item: SegmentItem,
  display?: RowDisplay
): Array<[string, string]> {
  const entries: Array<[string, string]> = [];
  const titleKey = itemTitleKey(item, display);
  for (const [key, value] of Object.entries(item.payload)) {
    if (key === SEGMENT_TIME_KEY || value == null) continue;
    // A field holding a job is drawn by that job (title, chip, paragraph), not repeated here.
    if (key === titleKey || holdsJob(display, key)) continue;
    const format = display?.formats.get(key);
    if (typeof value === 'string') {
      if (value.trim()) {
        entries.push([
          key,
          // An enum value is drawn by its catalog name, else its stored value with the
          // underscores as spaces.
          format?.type === 'enum' && !format.valueNames?.[value.trim()]
            ? value.replace(/_/g, ' ')
            : formatFieldValue(value, format),
        ]);
      }
    } else if (typeof value === 'number' || typeof value === 'boolean') {
      entries.push([key, formatFieldValue(value, format)]);
    } else if (Array.isArray(value)) {
      // Objects are drawn only by the keys the catalog's `itemLabel` names.
      const labels = format?.itemLabel?.length
        ? value.map((part) => formatItemLabel(part, format.itemLabel!)).filter(Boolean)
        : [];
      const scalars = value.filter((part) => ['string', 'number', 'boolean'].includes(typeof part));
      const text = formatFieldValue([...scalars, ...labels], format);
      if (text) entries.push([key, text]);
    }
  }
  return entries;
}

/**
 * Split a row's detail entries by the lane block's display settings (the same rule the cards
 * use): the rows a row draws, in the block's order, and the ones behind its `＋ N more`
 * control (`more` fields, then keys the block does not name, by name). `hidden` fields are
 * dropped, and so are unnamed keys when the block hides them.
 *
 * With the block unread (no display, or no order) nothing is hidden and the entries keep the
 * order {@link itemDetailEntries} gave them, so a row never changes shape while the block
 * loads.
 */
export function splitItemDetails(
  entries: ReadonlyArray<[string, string]>,
  display?: RowDisplay
): { shown: Array<[string, string]>; more: Array<[string, string]> } {
  if (!display || display.order.length === 0) return { shown: [...entries], more: [] };
  const { shown, more } = splitForDisplay(
    Object.fromEntries(entries),
    display.order,
    display.showOf,
    display.unnamedKeys
  );
  return {
    shown: shown as Array<[string, string]>,
    more: more as Array<[string, string]>,
  };
}

// Search, coverage, timecode, transcript position (presentation math)

/** Case-insensitive lane match over namespace, label, item payloads. */
export function laneMatches(lane: Lane, items: SegmentItem[], query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (lane.namespace.toLowerCase().includes(q)) return true;
  if (lane.label.toLowerCase().includes(q)) return true;
  return items.some((item) =>
    Object.values(item.payload).some(
      (value) => typeof value === 'string' && value.toLowerCase().includes(q)
    )
  );
}

/** Coverage micro-bar spans as percentages of the duration. */
export function coverageSpans(
  items: SegmentItem[],
  durationMs: number
): Array<{ leftPct: number; widthPct: number }> {
  if (durationMs <= 0) return [];
  return items.map((item) => {
    const leftPct = Math.min(100, (item.startMs / durationMs) * 100);
    const widthPct = Math.max(
      0.5,
      Math.min(100 - leftPct, ((item.endMs - item.startMs) / durationMs) * 100)
    );
    return { leftPct, widthPct };
  });
}

/**
 * Timecode from milliseconds — `mm:ss`, widening to `h:mm:ss` past the hour.
 *
 * Transcripts are the long-form case: a 90-minute interview's cues used to
 * render as `65:00`, `66:00`, … because the minutes field was never wrapped.
 */
export function fmtMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** The transcript row containing `currentTime` (for the active highlight). */
export function activeTranscriptIndex(items: SegmentItem[], currentTimeMs: number): number {
  return items.findIndex((item) => currentTimeMs >= item.startMs && currentTimeMs < item.endMs);
}

// Provenance — who wrote a row, and when

/**
 * One provenance fact about a row, already resolved to display text.
 *
 * The API populates these sparsely and differently per writer: a pipeline row
 * carries a run id and no user, a manual row carries a user and no run, and an
 * older row may carry neither. So this is a LIST that is built from whatever is
 * present rather than a fixed record with placeholder dashes — a row should say
 * only what is actually known about it.
 */
export interface ProvenanceFact {
  /** Stable key for React and for tests (`actor` | `run` | `time`). */
  kind: 'actor' | 'run' | 'time';
  /** Rendered text, already localized/resolved by the caller's helpers. */
  text: string;
  /** Longer form for the title attribute (e.g. the untruncated id). */
  title?: string;
}

/** How long an opaque id may render before it is truncated to its tail. */
const ID_TAIL = 8;

/**
 * The tail of an opaque id, which is the part a reader actually matches against
 * a log line. Short ids are returned whole.
 */
export function idTail(id: string): string {
  return id.length > ID_TAIL ? `#${id.slice(-ID_TAIL)}` : `#${id}`;
}

/**
 * Build a row's provenance facts, omitting everything the row does not carry.
 *
 * `resolveUser` maps a user id to a friendly name (name → email → raw id), and
 * `formatWhen` localizes the timestamp; both are injected so this stays pure and
 * testable. `actorLabel` supplies the wording for a non-user writer type, which
 * is i18n-owned.
 */
export function provenanceFacts(
  item: SegmentItem,
  helpers: {
    resolveUser: (id: string) => string;
    formatWhen: (iso: string) => string;
    actorLabel: (type: NonNullable<SegmentItem['createdByType']>) => string;
  }
): ProvenanceFact[] {
  const facts: ProvenanceFact[] = [];

  // A machine writer's "who" is its TYPE, not the id it wrote under: an
  // api-key/service/workflow `createdBy` is a machine id the user directory
  // cannot resolve, so resolving it would print a bare UID. The id stays
  // available on hover for support, but the visible text is a friendly name.
  const type = item.createdByType;
  if (type && type !== 'user') {
    facts.push({
      kind: 'actor',
      text: helpers.actorLabel(type),
      title: item.createdBy ?? undefined,
    });
  } else if (item.createdBy) {
    facts.push({ kind: 'actor', text: helpers.resolveUser(item.createdBy), title: item.createdBy });
  }

  // Run provenance: the run id when present, else the execution it came
  // from — never both, since they identify the same write.
  const runId = item.createdByRunId ?? item.executionId;
  if (runId) {
    facts.push({ kind: 'run', text: idTail(runId), title: runId });
  }

  if (item.createdAt) {
    const when = helpers.formatWhen(item.createdAt);
    // A formatter given an unparseable date returns '' — omit rather than
    // render an empty separator.
    if (when) facts.push({ kind: 'time', text: when, title: item.createdAt });
  }

  return facts;
}
