/**
 * The Retries help line: matches the compiled fallback retrier's spacing, and fits
 * the 90-character cap in both languages for every input the control allows.
 */

import { describe, it, expect, beforeAll } from 'vitest';
import { i18n } from '@/i18n';
import type { TranslateFn } from '@/i18n';
import { HELP_CAP } from '../firstSentence';
import {
  DEFAULT_RETRY_BACKOFF_RATE,
  DEFAULT_RETRY_INTERVAL_SECONDS,
  formatWait,
  retryScheduleHelp,
  retryWaits,
} from '../retrySchedule';

let en: TranslateFn;
let fr: TranslateFn;

beforeAll(async () => {
  if (!i18n.isInitialized) await new Promise((r) => i18n.on('initialized', r));
  en = i18n.getFixedT('en', 'workflows') as TranslateFn;
  fr = i18n.getFixedT('fr', 'workflows') as TranslateFn;
});

describe('retryWaits', () => {
  it('matches the builder: interval × rate^(n−1), with the defaults 30 s and ×2', () => {
    expect(DEFAULT_RETRY_INTERVAL_SECONDS).toBe(30);
    expect(DEFAULT_RETRY_BACKOFF_RATE).toBe(2);
    expect(retryWaits({ attempts: 3 })).toEqual([30, 60, 120]);
    expect(retryWaits({ attempts: 4, intervalSeconds: 10, backoffRate: 1.5 })).toEqual([
      10, 15, 23, 34,
    ]);
    expect(retryWaits({ attempts: 2, intervalSeconds: 5, backoffRate: 1 })).toEqual([5, 5]);
  });

  it('applies the builder clamps', () => {
    expect(retryWaits({ attempts: 0 })).toEqual([]);
    expect(retryWaits({ attempts: -2 })).toEqual([]);
    expect(retryWaits({ attempts: 9 })).toHaveLength(5);
    expect(retryWaits({ attempts: 2, intervalSeconds: 0, backoffRate: 0.5 })).toEqual([1, 1]);
  });
});

describe('formatWait', () => {
  it.each([
    [0, '0 s'],
    [45, '45 s'],
    [60, '1 min'],
    [150, '2 min 30 s'],
    [3600, '1 h'],
    [5400, '1 h 30 min'],
    [291600, '81 h'],
  ])('%i s reads "%s"', (seconds, text) => {
    expect(formatWait(seconds, en)).toBe(text);
  });
});

describe('retryScheduleHelp', () => {
  it('lists every wait when it fits', () => {
    expect(retryScheduleHelp({ attempts: 3 }, en)).toBe(
      'Retries 3 times, after 30 s, 1 min, 2 min.'
    );
    expect(retryScheduleHelp({ attempts: 1 }, en)).toBe('Retries once, after 30 s.');
  });

  it('says there is no fallback retry at 0', () => {
    expect(retryScheduleHelp({ attempts: 0 }, en)).toBe(
      'No retries for failures the node does not classify.'
    );
  });

  it('falls back to the first and last waits when the list would pass the cap', () => {
    const schedule = { attempts: 5, intervalSeconds: 150, backoffRate: 3 };
    // 83 characters in full, so a 60-character cap forces the short form.
    expect(retryScheduleHelp(schedule, en)).toBe(
      'Retries 5 times, after 2 min 30 s, 7 min 30 s, 22 min 30 s, 1 h 8 min, 3 h 23 min.'
    );
    expect(retryScheduleHelp(schedule, en, 60)).toBe(
      'Retries 5 times, the first after 2 min 30 s, the last after 3 h 23 min.'
    );
  });

  it('is in French under the French translator', () => {
    expect(retryScheduleHelp({ attempts: 3 }, fr)).toBe(
      '3 nouvelles tentatives, après 30 s, 1 min, 2 min.'
    );
  });

  // Every count the Stepper allows, nine first waits across the NumberField's 1–3600 s
  // range, and every rate the segmented control offers: the line always fits the cap.
  const counts = [0, 1, 2, 3, 4, 5];
  const firstWaits = [1, 5, 15, 30, 45, 90, 150, 600, 3600];
  const rates = [1, 1.5, 2, 3];
  const inputs = counts.flatMap((attempts) =>
    firstWaits.flatMap((intervalSeconds) =>
      rates.map((backoffRate) => ({ attempts, intervalSeconds, backoffRate }))
    )
  );

  it(`fits ${HELP_CAP} characters for all ${inputs.length} inputs, in English and French`, () => {
    const over = inputs.flatMap((input) =>
      [en, fr]
        .map((t) => retryScheduleHelp(input, t))
        .filter((text) => text.length > HELP_CAP)
        .map((text) => `${JSON.stringify(input)} → ${text} (${text.length})`)
    );
    expect(over).toEqual([]);
  });

  it('never leaves an untranslated key in the line', () => {
    for (const input of inputs) {
      for (const t of [en, fr]) {
        expect(retryScheduleHelp(input, t)).not.toMatch(/NODE_PANEL|\{\{/);
      }
    }
  });
});
