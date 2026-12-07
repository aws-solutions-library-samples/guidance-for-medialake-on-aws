/**
 * SubtitleViewer model tests — the logic that decides what the player shows.
 */

import { describe, it, expect } from 'vitest';
import {
  activeCueIndex,
  cueAt,
  cuesFromLaneItems,
  formatCueTime,
  fractionToMs,
  isTurnStart,
  msToFraction,
  nextCueStart,
  parseSubtitleText,
  prevCueStart,
  rulerStepMs,
  speakerLegend,
  totalDurationMs,
  parseSubtitleSummary,
  groupFindings,
  thinFindings,
  dialogueLines,
  activeCues,
  nextGroupStart,
  prevGroupStart,
} from '@/features/asset-detail/components/players/subtitle/subtitleModel';

const cues = parseSubtitleText(`WEBVTT

1
00:00:01.000 --> 00:00:04.000
<v Alice>Good morning.

2
00:00:04.500 --> 00:00:06.000
<v Alice>Today's the day.

3
00:00:07.000 --> 00:00:09.000
<v Bob>Is it?

4
00:00:10.000 --> 00:00:12.000
Unattributed.
`);

describe('parseSubtitleText', () => {
  it('parses WebVTT with voice spans into ordered, indexed cues', () => {
    expect(cues.map((c) => [c.startMs, c.endMs, c.speaker, c.text])).toEqual([
      [1000, 4000, 'Alice', 'Good morning.'],
      [4500, 6000, 'Alice', "Today's the day."],
      [7000, 9000, 'Bob', 'Is it?'],
      [10000, 12000, null, 'Unattributed.'],
    ]);
    expect(cues.map((c) => c.index)).toEqual([0, 1, 2, 3]);
  });

  it('parses SRT with comma millis and NAME: prefixes, and strips tags', () => {
    const srt = parseSubtitleText(
      '1\n00:00:01,000 --> 00:00:02,000\nALICE: <i>Hi</i>\n\n2\n00:00:02,000 --> 00:00:03,000\nplain\n'
    );
    expect(srt[0]).toMatchObject({ speaker: 'ALICE', text: 'Hi', startMs: 1000, endMs: 2000 });
    expect(srt[1].speaker).toBeNull();
  });

  it('parses SBV', () => {
    const sbv = parseSubtitleText(
      '0:00:01.000,0:00:03.000\nHOST: Welcome\n\n0:00:03.000,0:00:05.000\nWeather\n'
    );
    expect(sbv).toHaveLength(2);
    expect(sbv[0]).toMatchObject({ speaker: 'HOST', text: 'Welcome' });
  });

  it('never throws and skips unparseable blocks', () => {
    expect(parseSubtitleText('not a subtitle\n\n00:00:x --> y\nz')).toEqual([]);
    expect(parseSubtitleText('')).toEqual([]);
  });

  it('sorts out-of-order cues and drops zero-duration ones', () => {
    const out = parseSubtitleText(
      '00:00:05.000 --> 00:00:06.000\nlater\n\n00:00:01.000 --> 00:00:01.000\nzero\n\n00:00:02.000 --> 00:00:03.000\nfirst\n'
    );
    expect(out.map((c) => c.text)).toEqual(['first', 'later']);
  });
});

describe('cuesFromLaneItems', () => {
  it('reads label/speaker from payload and skips empty or unplayable rows', () => {
    const out = cuesFromLaneItems([
      { id: 'b', startMs: 5000, endMs: 6000, payload: { label: 'B', speaker: 'Bob' } },
      { id: 'a', startMs: 1000, endMs: 2000, payload: { label: 'A', speaker: '  ' } },
      { id: 'x', startMs: 3000, endMs: 3000, payload: { label: 'zero' } },
      { id: 'y', startMs: 4000, endMs: 5000, payload: {} },
    ]);
    expect(out.map((c) => [c.id, c.speaker])).toEqual([
      ['a', null],
      ['b', 'Bob'],
    ]);
  });
});

describe('lookup + navigation', () => {
  it('activeCueIndex is the last cue that started at or before ms', () => {
    expect(activeCueIndex(cues, 0)).toBe(-1);
    expect(activeCueIndex(cues, 1000)).toBe(0);
    expect(activeCueIndex(cues, 4200)).toBe(0); // in the gap after cue 0
    expect(activeCueIndex(cues, 4500)).toBe(1);
    expect(activeCueIndex(cues, 99999)).toBe(3);
  });

  it('cueAt is null in a gap and the cue when inside', () => {
    expect(cueAt(cues, 4200)).toBeNull();
    expect(cueAt(cues, 7500)?.text).toBe('Is it?');
    expect(cueAt(cues, 9000)).toBeNull(); // end is exclusive
  });

  it('next/prev cue starts step through cue boundaries', () => {
    expect(nextCueStart(cues, 0)).toBe(1000);
    expect(nextCueStart(cues, 1000)).toBe(4500);
    expect(nextCueStart(cues, 12000)).toBeNull();
    expect(prevCueStart(cues, 4500)).toBe(1000); // sitting on a start goes back one
    expect(prevCueStart(cues, 5000)).toBe(4500); // mid-cue goes to its own start
    expect(prevCueStart(cues, 500)).toBeNull();
  });

  it('totalDurationMs is the latest end', () => {
    expect(totalDurationMs(cues)).toBe(12000);
    expect(totalDurationMs([])).toBe(0);
  });
});

describe('speakers', () => {
  it('legend counts cues per speaker, most first, unattributed excluded', () => {
    expect(speakerLegend(cues)).toEqual([
      { speaker: 'Alice', cueCount: 2 },
      { speaker: 'Bob', cueCount: 1 },
    ]);
  });

  it('isTurnStart marks the first cue and every speaker change', () => {
    expect([0, 1, 2, 3].map((i) => isTurnStart(cues, i))).toEqual([true, false, true, true]);
  });
});

describe('timeline geometry', () => {
  it('fraction <-> ms round-trips and clamps', () => {
    expect(msToFraction(6000, 12000)).toBe(0.5);
    expect(msToFraction(-1, 12000)).toBe(0);
    expect(msToFraction(99999, 12000)).toBe(1);
    expect(fractionToMs(0.25, 12000)).toBe(3000);
    expect(fractionToMs(2, 12000)).toBe(12000);
    expect(msToFraction(5, 0)).toBe(0);
  });

  it('rulerStepMs yields at most ~12 ticks', () => {
    for (const d of [5000, 60000, 600000, 3600000, 7200000]) {
      expect(d / rulerStepMs(d)).toBeLessThanOrEqual(12);
    }
  });

  it('formatCueTime renders mm:ss.mmm with hours only when needed', () => {
    expect(formatCueTime(0)).toBe('00:00.000');
    expect(formatCueTime(61500)).toBe('01:01.500');
    expect(formatCueTime(3723004)).toBe('1:02:03.004');
  });
});

describe('parseSubtitleSummary', () => {
  it('returns null for absent or malformed values', () => {
    expect(parseSubtitleSummary(undefined)).toBeNull();
    expect(parseSubtitleSummary({ validationStatus: 'meh' })).toBeNull();
    expect(parseSubtitleSummary('errors')).toBeNull();
  });

  it('reads the schema-shaped block and drops findings missing a cue or time', () => {
    const s = parseSubtitleSummary({
      validationStatus: 'warnings',
      errorCount: 0,
      warningCount: 2,
      cueCount: 40,
      durationMs: 90000,
      speakerCount: 2,
      speakers: ['A', 'B'],
      language: 'en',
      findings: [
        { severity: 'warning', code: 'overlap', cue: 3, atMs: 4000, message: 'x' },
        { severity: 'warning', code: 'too_short', cue: 9, message: 'no time' },
        { severity: 'bogus', code: 'overlap', cue: 1, atMs: 1 },
      ],
    });
    expect(s?.validationStatus).toBe('warnings');
    expect(s?.findings).toEqual([
      { severity: 'warning', code: 'overlap', cue: 3, atMs: 4000, message: 'x' },
    ]);
    expect(s?.cueCount).toBe(40);
    expect(s?.language).toBe('en');
  });

  it('derives counts from findings when the counters are missing', () => {
    const s = parseSubtitleSummary({
      validationStatus: 'errors',
      findings: [
        { severity: 'error', code: 'empty_cue', cue: 0, atMs: 0, message: '' },
        { severity: 'warning', code: 'overlap', cue: 1, atMs: 10, message: '' },
      ],
    });
    expect(s?.errorCount).toBe(1);
    expect(s?.warningCount).toBe(1);
  });
});

const f = (code: string, atMs: number, severity: 'error' | 'warning' = 'warning') => ({
  severity,
  code,
  cue: atMs / 100,
  atMs,
  message: code + ' at ' + atMs,
});

describe('groupFindings', () => {
  it('collapses to one entry per code, errors first then by frequency', () => {
    const groups = groupFindings([
      f('reading_speed', 3000),
      f('reading_speed', 1000),
      f('duplicate_text', 2000),
      f('empty_cue', 500, 'error'),
      f('reading_speed', 5000),
    ]);
    expect(groups.map((g) => [g.code, g.count, g.severity])).toEqual([
      ['empty_cue', 1, 'error'],
      ['reading_speed', 3, 'warning'],
      ['duplicate_text', 1, 'warning'],
    ]);
    // occurrences in time order — 'next occurrence' walks this
    expect(groups[1].items.map((i) => i.atMs)).toEqual([1000, 3000, 5000]);
  });

  it('marks a group as error when any occurrence is one', () => {
    const groups = groupFindings([f('overlap', 10), f('overlap', 20, 'error')]);
    expect(groups[0].severity).toBe('error');
  });

  it('returns nothing for no findings', () => {
    expect(groupFindings(undefined)).toEqual([]);
  });
});

describe('thinFindings', () => {
  it('keeps every error and thins clustered warnings', () => {
    const dense = Array.from({ length: 40 }, (_, i) => f('reading_speed', i * 100));
    const kept = thinFindings([...dense, f('empty_cue', 550, 'error')], 100000);
    // 40 warnings inside 4% of a 100 s timeline collapse to a handful; the error survives
    expect(kept.filter((k) => k.severity === 'warning').length).toBeLessThan(12);
    expect(kept.filter((k) => k.severity === 'error')).toHaveLength(1);
  });

  it('keeps well-separated warnings and orders by time', () => {
    const kept = thinFindings([f('overlap', 90000), f('overlap', 1000)], 100000);
    expect(kept.map((k) => k.atMs)).toEqual([1000, 90000]);
  });
});

describe('dialogueLines', () => {
  it('splits a two-speaker dash exchange into lines, keeping the dashes', () => {
    expect(dialogueLines('-You got someplace to be?\n-No, no.')).toEqual([
      '-You got someplace to be?',
      '-No, no.',
    ]);
  });

  it('folds a continuation line into the exchange line before it', () => {
    expect(dialogueLines("-No, okay-okay.\n-Huh? I'd blow him myself,\nbut I don't think")).toEqual(
      ['-No, okay-okay.', "-Huh? I'd blow him myself, but I don't think"]
    );
  });

  it('is null for ordinary cues, including a single leading dash', () => {
    expect(dialogueLines('Let me ask you a question.\nHow long do you look')).toBeNull();
    expect(dialogueLines('-Just one line.')).toBeNull();
  });
});

describe('split-cue groups', () => {
  const cue = (id: string, startMs: number, endMs: number, speaker?: string) =>
    ({ id, index: 0, startMs, endMs, text: id, speaker: speaker ?? null }) as never;
  // Billy + Patty share cue 2 (1 ms apart, same end); cue 3 follows.
  const cues = [
    cue('a', 0, 1000, 'BILLY'),
    cue('b1', 2000, 4000, 'BILLY'),
    cue('b2', 2001, 4000, 'PATTY'),
    cue('c', 5000, 6000, 'PATTY'),
  ];

  it('activeCues returns every row of a split cue', () => {
    expect(activeCues(cues, 3000).map((c: { id: string }) => c.id)).toEqual(['b1', 'b2']);
    expect(activeCues(cues, 500).map((c: { id: string }) => c.id)).toEqual(['a']);
    expect(activeCues(cues, 4500)).toEqual([]);
  });

  it('next skips the sibling rows of the current group', () => {
    expect(nextGroupStart(cues, 2000)).toBe(5000);
    expect(nextGroupStart(cues, 2001)).toBe(5000);
    expect(nextGroupStart(cues, 0)).toBe(2000);
  });

  it('prev lands on the previous group start, not a sibling', () => {
    expect(prevGroupStart(cues, 5000)).toBe(2000);
    expect(prevGroupStart(cues, 2001)).toBe(0);
    expect(prevGroupStart(cues, 3000)).toBe(2000);
  });
});
