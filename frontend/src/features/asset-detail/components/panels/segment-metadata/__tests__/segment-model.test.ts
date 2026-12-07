/**
 * Segment Metadata pure helpers — the timeline metadata model.
 */
import { describe, it, expect } from 'vitest';
import {
  activeTranscriptIndex,
  coverageSpans,
  fmtMs,
  foldBarsIntoLanes,
  isProseLane,
  itemConfidence,
  itemDetailEntries,
  humanizeFieldKey,
  itemEntityKey,
  itemLevel,
  itemPrimaryText,
  laneChip,
  laneCount,
  laneVersions,
  laneMatches,
  visibilityKey,
  levelLabel,
  levelValues,
  provenanceFacts,
  rowInProgress,
  rowAdBreak,
  rowPart,
  speakerDisplayName,
  transcriptSpeakerMode,
  turnForCue,
  turnSpeakerLabel,
  appearanceLabel,
  type FaceLabelSet,
  type SpeakerLabels,
  idTail,
  visibleItems,
  type Lane,
} from '../segment-model';
import type { MarkerBar, SegmentItem } from '../../../../api/segments';
import type { LaneLevels } from '../../../../api/namespace-catalog';

const bar = (overrides: Partial<MarkerBar> = {}): MarkerBar => ({
  id: `${overrides.namespace ?? 'audio.transcript'}:${overrides.alias ?? 'production'}`,
  namespace: 'audio.transcript',
  alias: 'production',
  visibilityKey: 'audio.transcript',
  label: 'Transcript',
  group: 'Audio',
  order: 1,
  version: 1,
  colorToken: 'speech',
  colorHue: null,
  colorOverride: 'sky',
  markerCount: 2,
  flattenedCount: 0,
  levels: null,
  editable: false,
  editEndpoint: null,
  editableFields: [],
  outstandingCandidate: null,
  defaultVisible: true,
  ...overrides,
});

const item = (overrides: Partial<SegmentItem>): SegmentItem => ({
  id: 's1',
  timeRange: null,
  startMs: 0,
  endMs: 1000,
  payload: {},
  createdBy: 'u1',
  createdByType: 'user',
  ...overrides,
});

/** One folded lane, built the way the tab builds it — through the projection. */
const lane = (...bars: MarkerBar[]): Lane => foldBarsIntoLanes(bars)[0].lanes[0];

describe('isProseLane', () => {
  it('reads the transcript family and lyrics as prose', () => {
    expect(isProseLane('audio.transcript')).toBe(true);
    expect(isProseLane('audio.transcript.alt')).toBe(true);
    expect(isProseLane('audio.transcript.translation')).toBe(true);
    expect(isProseLane('audio.music.lyrics')).toBe(true);
  });

  it('reads the SHIPPED lyrics lane as prose', () => {
    // `audio.lyrics` is what the lyrics producer writes — `audio.music.lyrics` was
    // the proposed name, withdrawn before the schema was seeded. Missing this is
    // what sent lyric cues to the timecoded-row renderer, which is single-line, so
    // a full lyric line displayed ellipsised with no way to read the rest.
    expect(isProseLane('audio.lyrics')).toBe(true);
    expect(isProseLane('audio.lyrics.translation')).toBe(true);
  });

  it('does not treat every audio lane as prose', () => {
    // Diarization is boundaries with a speaker label and no words; rendering it
    // in the transcript reader would show an empty column.
    expect(isProseLane('audio.speaker-turns')).toBe(false);
    expect(isProseLane('audio')).toBe(false);
  });

  it('does not match a lane that merely starts with the same characters', () => {
    expect(isProseLane('audio.transcripts-archive')).toBe(false);
    expect(isProseLane('structure.shots')).toBe(false);
    // The asset-grain lyrics summary. Real namespace, one character away from the
    // segment lane, and NOT prose — it is a single metadata record, not cues. The
    // prefix test is `=== p || startsWith(p + '.')` precisely so `_summary` misses.
    expect(isProseLane('audio.lyrics_summary')).toBe(false);
  });
});

describe('foldBarsIntoLanes', () => {
  it('preserves the SERVER order rather than re-sorting', () => {
    // The projection already orders by (groupOrder, group, order, namespace, alias)
    // so the player's mount budget and this list agree by construction. Sorting
    // again here would be a second ordering rule free to disagree with the first,
    // which is the class of bug this replaced.
    const groups = foldBarsIntoLanes([
      bar({ namespace: 'editorial.stories', group: 'Editorial' }),
      bar({ namespace: 'audio.transcript', group: 'Audio' }),
      bar({ namespace: 'audio.speaker-turns', group: 'Audio' }),
      bar({ namespace: 'structure.shots', group: 'Structure' }),
    ]);
    expect(groups.map((g) => g.group)).toEqual(['Editorial', 'Audio', 'Structure']);
    expect(groups[1].lanes.map((l) => l.namespace)).toEqual([
      'audio.transcript',
      'audio.speaker-turns',
    ]);
  });

  it('folds a lane\u2019s two alias bars into ONE row', () => {
    // The player mounts production and candidate as separate bars; a tab lane has
    // one body, so the pair has to become one row with a chip describing both.
    const groups = foldBarsIntoLanes([
      bar({ alias: 'production', version: 3, markerCount: 7 }),
      bar({ alias: 'candidate', version: 4, markerCount: 9 }),
    ]);
    const lanes = groups.flatMap((g) => g.lanes);
    expect(lanes).toHaveLength(1);
    // `barId` is carried through per alias, not rebuilt: a row that wants to name
    // its marker bar (to select it) must use the server's id, and the two aliases
    // are two different bars.
    expect(lanes[0].production).toEqual({
      version: 3,
      markerCount: 7,
      barId: 'audio.transcript:production',
    });
    expect(lanes[0].candidate).toEqual({
      version: 4,
      markerCount: 9,
      barId: 'audio.transcript:candidate',
    });
  });

  it('lifts the server-resolved display fields, with no client fallback', () => {
    const l = lane(bar({ label: 'Faces', group: 'Appearances', colorToken: 'people' }));
    expect(l.label).toBe('Faces');
    expect(l.group).toBe('Appearances');
    expect(l.colorToken).toBe('people');
    expect(l.colorOverride).toBe('sky');
    expect(l.visibilityKey).toBe('audio.transcript');
  });

  it('re-opens a group when a later bar returns to it', () => {
    // Grouping follows the server sequence rather than bucketing globally: if the
    // projection ever interleaves, the rendered sections must match what it sent
    // instead of silently regrouping into something it did not order.
    const groups = foldBarsIntoLanes([
      bar({ namespace: 'a.one', group: 'A' }),
      bar({ namespace: 'b.one', group: 'B' }),
      bar({ namespace: 'a.two', group: 'A' }),
    ]);
    expect(groups.map((g) => g.group)).toEqual(['A', 'B', 'A']);
  });

  it('reports a lane editable when EITHER alias is, and carries the field list', () => {
    const l = lane(
      bar({ alias: 'production', editable: false }),
      bar({
        alias: 'candidate',
        version: 2,
        editable: true,
        editEndpoint: 'assets/a1/segments',
        editableFields: ['label', 'notes'],
      })
    );
    expect(l.editable).toBe(true);
    expect(l.editEndpoint).toBe('assets/a1/segments');
    expect(l.editableFields).toEqual(['label', 'notes']);
  });

  it('returns nothing for an empty projection', () => {
    expect(foldBarsIntoLanes([])).toEqual([]);
  });
});

describe('laneVersions', () => {
  it('lifts the two numbers the alias rule needs', () => {
    expect(
      laneVersions(
        lane(bar({ alias: 'production', version: 3 }), bar({ alias: 'candidate', version: 4 }))
      )
    ).toEqual({ production: 3, candidate: 4 });
    expect(laneVersions(lane(bar({ alias: 'candidate', version: 2 })))).toEqual({
      production: null,
      candidate: 2,
    });
  });
});

describe('laneChip / laneCount', () => {
  it('reads through production and reports a newer pending candidate', () => {
    const l = lane(
      bar({ alias: 'production', version: 3, markerCount: 7 }),
      bar({ alias: 'candidate', version: 4, markerCount: 9 })
    );
    expect(laneChip(l)).toEqual({ alias: 'production', version: 3, pendingCandidate: 4 });
    expect(laneCount(l, 'production')).toBe(7);
    expect(laneCount(l, 'candidate')).toBe(9);
  });

  it('reports no pending when the lane has only production', () => {
    // A candidate EQUAL to production is suppressed by the projection itself
    // (`_alias_states`), so it never reaches this fold — which is why there is no
    // equality re-check here.
    expect(laneChip(lane(bar({ alias: 'production', version: 3 }))).pendingCandidate).toBeNull();
  });

  it('falls back to candidate when production is unset (gated lane)', () => {
    const l = lane(bar({ alias: 'candidate', version: 2, markerCount: 5 }));
    expect(laneChip(l)).toEqual({ alias: 'candidate', version: 2, pendingCandidate: null });
    expect(laneCount(l, 'candidate')).toBe(5);
  });

  it('reports an unpublished lane honestly', () => {
    // No bars at all for the namespace: the fold produces no lane, so the tab
    // renders its empty state rather than a lane with a null chip.
    expect(foldBarsIntoLanes([])).toEqual([]);
  });

  it('counts nothing when no alias is being read', () => {
    expect(laneCount(lane(bar()), null)).toBe(0);
  });
});

describe('levels', () => {
  const levels: LaneLevels = {
    field: 'shotType',
    display: 'nested',
    values: [
      { value: 'wide', label: 'Wide', order: 1 },
      { value: 'close', label: 'Close-up', order: 2 },
    ],
  };

  it('keys level visibility as {namespace}:{value}', () => {
    expect(visibilityKey('structure.shots', 'wide')).toBe('structure.shots:wide');
  });

  it('keys a whole lane as the bare namespace', () => {
    // The same key space the server sends as a marker bar's `visibilityKey`, so
    // a 👁 toggle in the tab moves the bar and vice versa.
    expect(visibilityKey('structure.shots')).toBe('structure.shots');
    expect(visibilityKey('structure.shots', null)).toBe('structure.shots');
    expect(visibilityKey('structure.shots', '')).toBe('structure.shots');
  });

  it('offers declared values in order, extended by undeclared values present in data', () => {
    const items = [
      item({ payload: { shotType: 'aerial' } }),
      item({ id: 's2', payload: { shotType: 'wide' } }),
    ];
    expect(levelValues(levels, items)).toEqual(['wide', 'close', 'aerial']);
    expect(levelLabel(levels, 'close')).toBe('Close-up');
    expect(levelLabel(levels, 'aerial')).toBe('aerial');
  });

  it('filters hidden levels but never hides unleveled items', () => {
    const items = [
      item({ id: 'a', payload: { shotType: 'wide' } }),
      item({ id: 'b', payload: { shotType: 'close' } }),
      item({ id: 'c', payload: {} }), // unleveled
    ];
    const shown = visibleItems(items, 'structure.shots', levels, ['structure.shots:close']);
    expect(shown.map((i) => i.id)).toEqual(['a', 'c']);
    expect(itemLevel(levels, items[0])).toBe('wide');
    expect(itemLevel(levels, items[2])).toBeNull();
  });

  it('passes everything through without a levels block', () => {
    const items = [item({}), item({ id: 's2' })];
    expect(visibleItems(items, 'ns', null, ['ns:x'])).toHaveLength(2);
  });
});

describe('payload presentation', () => {
  it('renders label as primary, other fields as details, confidence typed', () => {
    const i = item({
      payload: { label: 'Dawn breaks.', speaker: 'speaker_0', confidence: 0.91, translated: false },
    });
    expect(itemPrimaryText(i)).toBe('Dawn breaks.');
    expect(itemConfidence(i)).toBe(0.91);
    expect(itemDetailEntries(i)).toEqual([
      ['speaker', 'speaker_0'],
      ['translated', 'false'],
    ]);
  });

  it('falls back to the first string field without a label', () => {
    expect(itemPrimaryText(item({ payload: { headline: 'Goal!' } }))).toBe('Goal!');
    expect(itemPrimaryText(item({ payload: { score: 3 } }))).toBe('');
  });

  it('renders scalar arrays as a list and skips empty ones', () => {
    const i = item({
      payload: {
        label: 'Story',
        people: ['Rodney Baylis', 'Warren Ashby'],
        locations: [],
        keywords: ['ETF', ' ', 'Solana'],
      },
    });
    expect(itemDetailEntries(i)).toEqual([
      ['people', 'Rodney Baylis, Warren Ashby'],
      ['keywords', 'ETF, Solana'],
    ]);
  });

  it('shows closed-vocabulary tokens as words but leaves free text alone', () => {
    const i = item({ payload: { label: 'x', storyType: 'programme_frame', speaker: 'speaker_0' } });
    expect(itemDetailEntries(i)).toEqual([
      ['speaker', 'speaker_0'],
      ['storyType', 'programme frame'],
    ]);
  });

  it('orders known fields consistently whatever the payload order', () => {
    const i = item({
      payload: {
        label: 'x',
        keywords: ['k'],
        sentiment: 'neutral',
        score: 3,
        summary: 's',
        people: ['p'],
        storyType: 'report',
      },
    });
    expect(itemDetailEntries(i).map(([key]) => key)).toEqual([
      'summary',
      'storyType',
      'sentiment',
      'people',
      'keywords',
      'score',
    ]);
  });

  it('humanizes unmapped field names', () => {
    expect(humanizeFieldKey('storyType')).toBe('Story type');
    expect(humanizeFieldKey('story_type')).toBe('Story type');
    expect(humanizeFieldKey('score')).toBe('Score');
  });

  it('never surfaces the injected timerange as a detail', () => {
    const i = item({ payload: { timerange: { start_time: { value: 0, rate: 1 } }, label: 'x' } });
    expect(itemDetailEntries(i)).toEqual([]);
  });
});

describe('laneMatches', () => {
  it('matches namespace, label, and loaded payload text; empty passes', () => {
    const l = lane(bar());
    expect(laneMatches(l, [], '')).toBe(true);
    expect(laneMatches(l, [], 'transcript')).toBe(true); // server-resolved label
    expect(laneMatches(l, [], 'audio.tr')).toBe(true); // namespace
    expect(laneMatches(l, [item({ payload: { label: 'Opening scene' } })], 'opening')).toBe(true);
    expect(laneMatches(l, [], 'zzz')).toBe(false);
  });
});

describe('coverageSpans', () => {
  it('positions spans as percentages and hides without duration', () => {
    const spans = coverageSpans([item({ startMs: 1000, endMs: 2000 })], 10_000);
    expect(spans[0].leftPct).toBe(10);
    expect(spans[0].widthPct).toBe(10);
    expect(coverageSpans([item({})], 0)).toEqual([]);
  });
});

describe('activeTranscriptIndex', () => {
  it('finds the row containing currentTime (half-open)', () => {
    const rows = [
      item({ startMs: 0, endMs: 5000 }),
      item({ id: 's2', startMs: 5000, endMs: 9000 }),
    ];
    expect(activeTranscriptIndex(rows, 4999)).toBe(0);
    expect(activeTranscriptIndex(rows, 5000)).toBe(1);
    expect(activeTranscriptIndex(rows, 9000)).toBe(-1);
  });
});

describe('fmtMs', () => {
  it('formats sub-hour times as mm:ss', () => {
    expect(fmtMs(0)).toBe('00:00');
    expect(fmtMs(5948)).toBe('00:06');
    expect(fmtMs(90_000)).toBe('01:30');
    expect(fmtMs(59 * 60_000 + 59_000)).toBe('59:59');
  });

  it('wraps into hours instead of overflowing the minutes field', () => {
    // A 90-minute interview's cues used to read 65:00, 90:00, …
    expect(fmtMs(60 * 60_000)).toBe('1:00:00');
    expect(fmtMs(65 * 60_000)).toBe('1:05:00');
    expect(fmtMs(2 * 60 * 60_000 + 3 * 60_000 + 4_000)).toBe('2:03:04');
  });

  it('clamps negatives to zero', () => {
    expect(fmtMs(-1000)).toBe('00:00');
  });
});

describe('provenanceFacts', () => {
  const helpers = {
    resolveUser: (id: string) => (id === 'usr-alice' ? 'Alice Ng' : id),
    formatWhen: (iso: string) => (iso === 'bad' ? '' : `on ${iso.slice(0, 10)}`),
    actorLabel: (type: string) => `by ${type}`,
  };
  const row = (over: Record<string, unknown> = {}) =>
    ({
      id: 's1',
      timeRange: null,
      startMs: 0,
      endMs: 1000,
      payload: {},
      createdBy: null,
      createdByType: null,
      ...over,
    }) as never;

  it('omits every fact the row does not carry', () => {
    // An older row with no provenance renders nothing rather than dashes.
    expect(provenanceFacts(row(), helpers)).toEqual([]);
  });

  it('resolves a human writer to a friendly name, keeping the id on hover', () => {
    const facts = provenanceFacts(row({ createdBy: 'usr-alice', createdByType: 'user' }), helpers);
    expect(facts).toEqual([{ kind: 'actor', text: 'Alice Ng', title: 'usr-alice' }]);
  });

  it('falls back to the raw id when the directory cannot resolve it', () => {
    const facts = provenanceFacts(row({ createdBy: 'usr-ghost', createdByType: 'user' }), helpers);
    expect(facts[0].text).toBe('usr-ghost');
  });

  it('names the TYPE for a machine writer instead of printing its machine id', () => {
    // An api-key/service/workflow `createdBy` is not in the user directory, so
    // resolving it would surface a bare UID to the reader.
    const facts = provenanceFacts(row({ createdBy: 'ak-1', createdByType: 'api_key' }), helpers);
    expect(facts[0]).toEqual({ kind: 'actor', text: 'by api_key', title: 'ak-1' });
  });

  it('prefers the run id over the execution id (same write, one fact)', () => {
    const facts = provenanceFacts(
      row({ createdByRunId: 'run-abcdef123456', executionId: 'exec-9' }),
      helpers
    );
    expect(facts.filter((f) => f.kind === 'run')).toEqual([
      { kind: 'run', text: '#ef123456', title: 'run-abcdef123456' },
    ]);
  });

  it('uses the execution id when there is no run id', () => {
    const facts = provenanceFacts(row({ executionId: 'exec-9' }), helpers);
    expect(facts[0]).toEqual({ kind: 'run', text: '#exec-9', title: 'exec-9' });
  });

  it('drops a timestamp the formatter could not parse', () => {
    expect(provenanceFacts(row({ createdAt: 'bad' }), helpers)).toEqual([]);
    expect(provenanceFacts(row({ createdAt: '2026-07-12T00:00:00Z' }), helpers)).toEqual([
      { kind: 'time', text: 'on 2026-07-12', title: '2026-07-12T00:00:00Z' },
    ]);
  });

  it('orders facts actor → run → time', () => {
    const facts = provenanceFacts(
      row({
        createdBy: 'usr-alice',
        createdByType: 'user',
        createdByRunId: 'run-1',
        createdAt: '2026-07-12T00:00:00Z',
      }),
      helpers
    );
    expect(facts.map((f) => f.kind)).toEqual(['actor', 'run', 'time']);
  });
});

describe('idTail', () => {
  it('truncates a long opaque id to the tail a log line shows', () => {
    expect(idTail('run-abcdef123456')).toBe('#ef123456');
  });

  it('leaves a short id whole', () => {
    expect(idTail('run-1')).toBe('#run-1');
  });
});

describe('itemEntityKey — per-entity colour', () => {
  it('reads the declared payload field', () => {
    expect(itemEntityKey(item({ payload: { personId: 'p-42' } }), 'personId')).toBe('p-42');
  });

  it('is null when the lane declares no colorBy', () => {
    // An undeclared lane must not colour anything: guessing at a field name is how
    // an internal id ends up driving colour.
    expect(itemEntityKey(item({ payload: { personId: 'p-42' } }), null)).toBeNull();
  });

  it('is null when the row carries no value for the field', () => {
    // An unidentified face. No dot beats a colour hashed from nothing.
    expect(itemEntityKey(item({ payload: {} }), 'personId')).toBeNull();
    expect(itemEntityKey(item({ payload: { personId: '   ' } }), 'personId')).toBeNull();
    expect(itemEntityKey(item({ payload: { personId: null } }), 'personId')).toBeNull();
  });

  it('accepts a NUMERIC speaker index', () => {
    // Diarization commonly emits speaker 0/1/2. Refusing numbers would leave the
    // commonest speaker lane uncoloured.
    expect(itemEntityKey(item({ payload: { speaker: 0 } }), 'speaker')).toBe('0');
    expect(itemEntityKey(item({ payload: { speaker: 2 } }), 'speaker')).toBe('2');
  });

  it('rejects a non-finite number and a non-scalar', () => {
    expect(itemEntityKey(item({ payload: { speaker: Number.NaN } }), 'speaker')).toBeNull();
    expect(itemEntityKey(item({ payload: { speaker: { id: 1 } } }), 'speaker')).toBeNull();
    expect(itemEntityKey(item({ payload: { speaker: true } }), 'speaker')).toBeNull();
  });

  it('trims, so whitespace does not mint a second entity', () => {
    expect(itemEntityKey(item({ payload: { personId: ' p-42 ' } }), 'personId')).toBe('p-42');
  });
});

describe('foldBarsIntoLanes — colorBy', () => {
  it("carries the projection's colorBy onto the lane", () => {
    expect(lane(bar({ colorBy: 'personId' })).colorBy).toBe('personId');
  });

  it('is null when the projection sent none', () => {
    expect(lane(bar()).colorBy).toBeNull();
  });
});

describe('the speaker lane', () => {
  it('labels and words speakerRole like role', () => {
    const entries = itemDetailEntries({
      id: 's1',
      timeRange: { startTime: 0, duration: 1 },
      payload: {
        label: 'Tom Bertrand',
        affiliation: 'Anchor, Northwind',
        speakerRole: 'voice_over',
      },
    } as never);
    expect(entries).toEqual([
      ['speakerRole', 'voice over'],
      ['affiliation', 'Anchor, Northwind'],
    ]);
  });
});

describe('speakerDisplayName', () => {
  it('preserves a real name carried directly in the speaker field', () => {
    expect(
      speakerDisplayName(item({ payload: { speaker: 'Alice Example' } }), (n) => `Speaker ${n}`)
    ).toBe('Alice Example');
  });
});

describe('a live interview lane row', () => {
  const live = item({
    payload: { label: 'Interview', headline: 'On the budget', status: 'live' },
  });
  const final = item({ payload: { label: 'Interview', status: 'final' } });

  it('is in progress while its status is live, and not once final', () => {
    expect(rowInProgress(live)).toBe(true);
    expect(rowInProgress(final)).toBe(false);
    expect(rowInProgress(item({ payload: { label: 'x' } }))).toBe(false);
  });

  it('shows the analysis state as a chip, not as a Status field', () => {
    expect(itemDetailEntries(live).map(([key]) => key)).not.toContain('status');
    expect(itemDetailEntries(final).map(([key]) => key)).not.toContain('status');
  });

  it("keeps a lane's own status values as data", () => {
    const own = item({ payload: { label: 'Story', status: 'embargoed' } });
    expect(itemDetailEntries(own)).toContainEqual(['status', 'embargoed']);
  });
});

describe('interview parts and ad breaks', () => {
  const parts = [
    { start_time: 0, end_time: 300 },
    { start_time: 420, end_time: 700 },
  ];
  const second = item({ payload: { label: 'Interview', status: 'final', part: 2, parts } });
  const adBreak = item({ payload: { label: 'Ad break', kind: 'ad_break', status: 'final' } });

  it('names the part of an interview an ad break cut, and nothing for a whole interview', () => {
    expect(rowPart(second)).toEqual({ number: 2, count: 2 });
    expect(rowPart(item({ payload: { label: 'Interview' } }))).toBeNull();
  });

  it('marks an ad break row', () => {
    expect(rowAdBreak(adBreak)).toBe(true);
    expect(rowAdBreak(second)).toBe(false);
  });

  it('shows the part and the break as chips, not as fields', () => {
    expect(itemDetailEntries(second).map(([key]) => key)).not.toEqual(
      expect.arrayContaining(['part', 'parts'])
    );
    expect(itemDetailEntries(adBreak).map(([key]) => key)).not.toContain('kind');
  });
});

describe('speakerDisplayName — diarizer and speaker id forms', () => {
  const label = (speaker: unknown) =>
    speakerDisplayName(item({ payload: { speaker } }), (n) => `Speaker ${n}`);

  it('numbers a single-run spk_N label from one', () => {
    expect(label('spk_0')).toBe('Speaker 1');
    expect(label('spk_2')).toBe('Speaker 3');
  });

  it('never shows a live window-scoped label', () => {
    expect(label('w03_spk_1')).toBeNull();
  });

  it('reads hour and global speaker ids as already one-based', () => {
    expect(label('H3')).toBe('Speaker 3');
    expect(label('H_4')).toBe('Speaker 4');
    expect(label('vs_12')).toBe('Speaker 12');
  });

  it('keeps the speaker_N rule', () => {
    expect(label('SPEAKER_00')).toBe('Speaker 1');
  });
});

describe('transcriptSpeakerMode', () => {
  const run = (id: string | null) => item({ id: `c-${id}`, createdByRunId: id });

  it('uses the turns lane whenever the asset has one', () => {
    expect(
      transcriptSpeakerMode({
        hasTurnsLane: true,
        hasMediaTimeline: true,
        items: [],
        fullyLoaded: false,
      })
    ).toBe('turns');
  });

  it('uses the rows of a fully loaded single-run transcript without a media timeline', () => {
    expect(
      transcriptSpeakerMode({
        hasTurnsLane: false,
        hasMediaTimeline: false,
        items: [run('r1'), run('r1')],
        fullyLoaded: true,
      })
    ).toBe('payload');
  });

  it('shows nothing before the last page has loaded', () => {
    expect(
      transcriptSpeakerMode({
        hasTurnsLane: false,
        hasMediaTimeline: false,
        items: [run('r1')],
        fullyLoaded: false,
      })
    ).toBe('none');
  });

  it('shows nothing for a transcript written by many runs, or with no run id', () => {
    const base = { hasTurnsLane: false, hasMediaTimeline: false, fullyLoaded: true };
    expect(transcriptSpeakerMode({ ...base, items: [run('r1'), run('r2')] })).toBe('none');
    expect(transcriptSpeakerMode({ ...base, items: [run(null)] })).toBe('none');
  });

  it('shows nothing for a one-window live transcript (it has a media timeline)', () => {
    expect(
      transcriptSpeakerMode({
        hasTurnsLane: false,
        hasMediaTimeline: true,
        items: [run('r1')],
        fullyLoaded: true,
      })
    ).toBe('none');
  });
});

describe('turnForCue', () => {
  const turn = (id: string, startMs: number, endMs: number) => item({ id, startMs, endMs });

  it('picks the turn with the largest overlap', () => {
    const turns = [turn('a', 0, 1_200), turn('b', 1_200, 5_000)];
    expect(turnForCue({ startMs: 1_000, endMs: 3_000 }, turns)?.id).toBe('b');
    expect(turnForCue({ startMs: 0, endMs: 1_100 }, turns)?.id).toBe('a');
  });

  it('is null when no turn overlaps', () => {
    expect(turnForCue({ startMs: 9_000, endMs: 9_500 }, [turn('a', 0, 1_000)])).toBeNull();
  });
});

describe('turnSpeakerLabel — the speaker-label rules', () => {
  const numbered = (n: number) => `Speaker ${n}`;
  const row = (payload: Record<string, unknown>) =>
    item({
      payload: {
        label: 'Hello',
        speaker: 'H2',
        speakerAssignmentId: 'a1b2c3d4e5f60718',
        ...payload,
      },
    });
  const labels = (overrides: Partial<SpeakerLabels> = {}): SpeakerLabels => ({
    voiceMatching: true,
    speakers: {},
    persons: {},
    ...overrides,
  });

  it('rule 1: names the speaker from its voice cluster, marked as recognised by voice', () => {
    const result = turnSpeakerLabel(
      row({ globalSpeakerId: 'vs_7' }),
      labels({
        speakers: {
          'a1b2c3d4e5f60718/H2': {
            status: 'active',
            globalSpeakerId: 'vs_7',
            number: 7,
            personId: 'p-ada',
            personName: 'Ada Example',
          },
        },
      }),
      numbered
    );
    expect(result).toEqual({ name: 'Ada Example', marker: 'voice', colorKey: 'p-ada' });
  });

  it('a name card wins over the voice cluster for its hour (rule 2 over rule 1)', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-card', nameSource: 'name_card' }),
      labels({
        speakers: {
          'a1b2c3d4e5f60718/H2': {
            status: 'active',
            globalSpeakerId: 'vs_7',
            personId: 'p-ada',
            personName: 'Ada Example',
          },
        },
        persons: { 'p-card': { status: 'active', name: 'Card Person', resolvedId: 'p-card' } },
      }),
      numbered
    );
    expect(result).toEqual({ name: 'Card Person', marker: null, colorKey: 'p-card' });
  });

  it('rule 2: a voice-matched person shows the voice marker', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-1', nameSource: 'voice_match' }),
      labels({ persons: { 'p-1': { status: 'active', name: 'Bea', resolvedId: 'p-1' } } }),
      numbered
    );
    expect(result).toEqual({ name: 'Bea', marker: 'voice', colorKey: 'p-1' });
  });

  it('rule 3: a spoken name is marked unverified', () => {
    const result = turnSpeakerLabel(
      row({ speakerName: 'Cleo', nameSource: 'transcript_inference' }),
      null,
      numbered
    );
    expect(result).toEqual({ name: 'Cleo', marker: 'unverified', colorKey: 'H2' });
  });

  it('a live person from the labels read wins over a spoken snapshot', () => {
    const result = turnSpeakerLabel(
      row({ speakerName: 'Cleo', nameSource: 'transcript_inference' }),
      labels({
        speakers: {
          'a1b2c3d4e5f60718/H2': { status: 'active', personId: 'p-c', personName: 'Cleo Example' },
        },
      }),
      numbered
    );
    expect(result.name).toBe('Cleo Example');
    expect(result.marker).toBe('voice');
  });

  it('rule 4: another stored name has no marker', () => {
    expect(
      turnSpeakerLabel(row({ speakerName: 'Dan', nameSource: 'human' }), null, numbered)
    ).toEqual({ name: 'Dan', marker: null, colorKey: 'H2' });
  });

  it('rule 5: the global speaker number, following merges through the labels read', () => {
    expect(turnSpeakerLabel(row({ globalSpeakerId: 'vs_4' }), null, numbered)).toEqual({
      name: 'Speaker 4',
      marker: null,
      colorKey: 'vs_4',
    });
    const merged = turnSpeakerLabel(
      row({ globalSpeakerId: 'vs_4' }),
      labels({
        speakers: {
          'a1b2c3d4e5f60718/H2': { status: 'active', globalSpeakerId: 'vs_2', number: 2 },
        },
      }),
      numbered
    );
    expect(merged).toEqual({ name: 'Speaker 2', marker: null, colorKey: 'vs_2' });
  });

  it('rule 6: the hour speaker', () => {
    expect(turnSpeakerLabel(row({}), null, numbered)).toEqual({
      name: 'Speaker 2',
      marker: null,
      colorKey: 'H2',
    });
  });

  it('ignores a voice-matched person when voice matching is off', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-1', nameSource: 'voice_match' }),
      labels({
        voiceMatching: false,
        persons: { 'p-1': { status: 'active', name: 'Bea', resolvedId: 'p-1' } },
      }),
      numbered
    );
    expect(result).toEqual({ name: 'Speaker 2', marker: null, colorKey: 'H2' });
  });

  it('ignores the voice person and global id once the voice data is deleted', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-1', nameSource: 'voice_match', globalSpeakerId: 'vs_9' }),
      labels({
        speakers: { 'a1b2c3d4e5f60718/H2': { status: 'deleted' } },
        persons: { 'p-1': { status: 'active', name: 'Bea', resolvedId: 'p-1' } },
      }),
      numbered
    );
    expect(result).toEqual({ name: 'Speaker 2', marker: null, colorKey: 'H2' });
  });

  it('ignores a deleted or erased person', () => {
    for (const status of ['deleted', 'erased']) {
      const result = turnSpeakerLabel(
        row({ personId: 'p-gone', nameSource: 'name_card' }),
        labels({ persons: { 'p-gone': { status } } }),
        numbered
      );
      expect(result).toEqual({ name: 'Speaker 2', marker: null, colorKey: 'H2' });
    }
  });

  it('rule 7: a single-run diarizer label, and never a window-scoped one', () => {
    expect(turnSpeakerLabel(item({ payload: { speaker: 'spk_0' } }), null, numbered).name).toBe(
      'Speaker 1'
    );
    expect(turnSpeakerLabel(item({ payload: { speaker: 'w02_spk_0' } }), null, numbered)).toEqual({
      name: null,
      marker: null,
      colorKey: null,
    });
  });
});

describe('turnSpeakerLabel — face name sources', () => {
  const numbered = (n: number) => `Speaker ${n}`;
  const persons = { 'p-face': { status: 'active', name: 'Ada Example' } };
  const row = (payload: Record<string, unknown>) =>
    item({ payload: { label: 'Hello', speaker: 'H2', ...payload } });
  const labels = (overrides: Partial<SpeakerLabels> = {}): SpeakerLabels => ({
    voiceMatching: true,
    speakers: {},
    persons,
    ...overrides,
  });

  it('marks a speaker named by the on-screen face', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-face', nameSource: 'face_match' }),
      labels({ faceMatching: true }),
      numbered
    );
    expect(result).toEqual({ name: 'Ada Example', marker: 'face', colorKey: 'p-face' });
  });

  it('marks a speaker named by voice and face agreeing', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-face', nameSource: 'voice_face_match' }),
      labels({ faceMatching: true }),
      numbered
    );
    expect(result.marker).toBe('voice_face');
  });

  it('drops a face-derived person once face matching is off', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-face', nameSource: 'face_match' }),
      labels({ faceMatching: false }),
      numbered
    );
    expect(result.name).toBe('Speaker 2');
    expect(result.marker).toBeNull();
  });

  it('drops a voice-and-face person when voice matching is off', () => {
    const result = turnSpeakerLabel(
      row({ personId: 'p-face', nameSource: 'voice_face_match' }),
      labels({ voiceMatching: false, faceMatching: true }),
      numbered
    );
    expect(result.name).toBe('Speaker 2');
  });
});

describe('appearanceLabel — the appearances.people lane', () => {
  const faceLabel = (n: string) => `Face ${n}`;
  const row = (payload: Record<string, unknown>) =>
    item({ payload: { faceAssignmentId: 'b1b2c3d4e5f60718', hourFaceId: 'F3', ...payload } });
  const labels = (overrides: Partial<FaceLabelSet> = {}): FaceLabelSet => ({
    faceMatching: true,
    faces: {},
    persons: { 'p-ada': { status: 'active', name: 'Ada Example' } },
    ...overrides,
  });

  it('names a recognised face by its person, marked as recognised by face', () => {
    const result = appearanceLabel(
      row({ personId: 'p-ada', nameSource: 'collection_match' }),
      labels(),
      faceLabel
    );
    expect(result).toEqual({ name: 'Ada Example', marker: 'face', colorKey: 'p-ada' });
  });

  it('names an unnamed global face by its current number, never the stored label', () => {
    const result = appearanceLabel(
      row({ label: 'Face 4', globalFaceId: 'fc_4', nameSource: 'machine_recurrence' }),
      labels({
        faces: { 'b1b2c3d4e5f60718/F3': { status: 'active', globalFaceId: 'fc_2', number: 2 } },
      }),
      faceLabel
    );
    expect(result).toEqual({ name: 'Face 2', marker: null, colorKey: 'fc_2' });
  });

  it('follows a cluster bound to a person since the row was written', () => {
    const result = appearanceLabel(
      row({ label: 'Face 4', globalFaceId: 'fc_4', nameSource: 'machine_recurrence' }),
      labels({
        faces: {
          'b1b2c3d4e5f60718/F3': {
            status: 'active',
            globalFaceId: 'fc_4',
            number: 4,
            personId: 'p-ada',
            personName: 'Ada Example',
          },
        },
      }),
      faceLabel
    );
    expect(result).toEqual({ name: 'Ada Example', marker: 'face', colorKey: 'p-ada' });
  });

  it('keeps a card-named face when face matching is off, drops a recognised one', () => {
    const off = labels({ faceMatching: false });
    expect(
      appearanceLabel(row({ personId: 'p-ada', nameSource: 'name_card' }), off, faceLabel).name
    ).toBe('Ada Example');
    expect(
      appearanceLabel(row({ personId: 'p-ada', nameSource: 'collection_match' }), off, faceLabel)
        .name
    ).toBe('Face F3');
  });

  it('labels an hour-only face by its hour face id', () => {
    expect(appearanceLabel(row({ nameSource: 'none' }), null, faceLabel).name).toBe('Face F3');
  });
});
