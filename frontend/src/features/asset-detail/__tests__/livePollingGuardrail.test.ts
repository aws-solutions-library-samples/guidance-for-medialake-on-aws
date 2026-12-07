/**
 * Guardrail: no live-source surface polls
 * faster than once a minute.
 *
 * A live source lands a window about once a minute, so a faster poll finds nothing new
 * and, multiplied by every open page, is the read load the spec removes. Every
 * `refetchInterval` in the live-source surfaces (the asset-detail feature and the
 * connector sources list) must go through a named fallback constant, and those
 * constants must be at least 60 s. Surfaces still below that are in
 * `KNOWN_BELOW_FLOOR` with the task that fixes them; the ledger is exact both ways.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { SOURCES_POLL_MS } from '@/features/connectors/api/sources';
import { LIVE_SOURCE_FALLBACK_POLL_MS, STALLED_SOURCE_FALLBACK_POLL_MS } from '../utils/liveSource';

const FLOOR_MS = 60_000;
const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..', '..');
// The connector sources list is the one live-source surface outside asset-detail; the
// rest of the connectors API (sync jobs, discovery) polls on its own schedule.
const SURFACES = [
  join(SRC, 'features', 'asset-detail'),
  join(SRC, 'features', 'connectors', 'api', 'sources.ts'),
];

/** `constant -> why` for intervals in these folders that read no live-source window. */
const NOT_LIVE_SOURCE: Record<string, string> = {
  RENDER_OUTCOME_POLL_MS:
    "a Reframe render's run-group outcome, polled only while it runs and for at most RENDER_WATCH_MS",
  STORAGE_REQUEST_POLL_MS:
    'an open storage placement or archive retrieval, polled only while one is in flight',
  RESTORE_POLL_INTERVAL_MS: 'a version restore request, polled only while its status is requested',
};

/** Named intervals a live surface may poll with. */
const ALLOWED_TOKENS = [
  'LIVE_SOURCE_FALLBACK_POLL_MS',
  'STALLED_SOURCE_FALLBACK_POLL_MS',
  'liveSourceRefetchInterval',
  'SOURCES_POLL_MS',
  ...Object.keys(NOT_LIVE_SOURCE),
];

/** `constant -> task` for intervals still under the floor. Shrink-only. */
const KNOWN_BELOW_FLOOR: Record<string, string> = {
  SOURCES_POLL_MS:
    'connector sources list moves to source.observed frames with a 60 s fallback (task 5.4)',
};

function* walk(dir: string): Generator<string> {
  if (!statSync(dir).isDirectory()) {
    yield dir;
    return;
  }
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name === '__tests__' || name === 'node_modules') continue;
      yield* walk(path);
    } else if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name)) {
      yield path;
    }
  }
}

function refetchIntervals(): { file: string; line: number; text: string }[] {
  const out: { file: string; line: number; text: string }[] = [];
  for (const root of SURFACES) {
    for (const file of walk(root)) {
      const lines = readFileSync(file, 'utf8').split('\n');
      lines.forEach((text, i) => {
        if (/refetchInterval/.test(text)) {
          // the interval expression may continue on the next lines
          const snippet = lines.slice(i, i + 4).join(' ');
          out.push({ file: relative(SRC, file), line: i + 1, text: snippet });
        }
      });
    }
  }
  return out;
}

describe('live-source polling floor', () => {
  it('every refetchInterval in a live surface uses a named fallback constant', () => {
    const offenders = refetchIntervals().filter(
      ({ text }) => !ALLOWED_TOKENS.some((token) => text.includes(token))
    );
    expect(offenders, JSON.stringify(offenders, null, 2)).toEqual([]);
  });

  it('the fallback constants are at least 60 s, except the ledgered ones', () => {
    const constants: Record<string, number> = {
      LIVE_SOURCE_FALLBACK_POLL_MS,
      STALLED_SOURCE_FALLBACK_POLL_MS,
      SOURCES_POLL_MS,
    };
    for (const [name, value] of Object.entries(constants)) {
      if (name in KNOWN_BELOW_FLOOR) {
        expect(
          value,
          `${name} is now at the floor — remove it from KNOWN_BELOW_FLOOR`
        ).toBeLessThan(FLOOR_MS);
      } else {
        expect(value, `${name} polls faster than once a minute`).toBeGreaterThanOrEqual(FLOOR_MS);
      }
    }
    expect(Object.keys(KNOWN_BELOW_FLOOR).every((k) => k in constants)).toBe(true);
  });

  it('scans something (guards a vacuous pass)', () => {
    expect(refetchIntervals().length).toBeGreaterThanOrEqual(3);
  });
});
