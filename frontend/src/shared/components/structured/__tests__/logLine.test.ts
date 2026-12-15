/**
 * logLine — Unit Tests.
 *
 * A log line is untrusted text, so the property that matters most is that
 * parsing never throws and never loses the line: whatever comes in, `raw` is the
 * input and the row has something to show.
 */

import { describe, expect, it } from 'vitest';
import {
  countLogLevels,
  formatLogInstant,
  formatLogTime,
  normalizeLogLevel,
  parseLogLine,
  splitLogEvent,
} from '../logLine';

const NODE_LINE = JSON.stringify({
  level: 'INFO',
  location: 'handler:42',
  message: 'proxy written',
  timestamp: '2026-01-01T00:00:00.000+00:00',
  service: 'node',
  correlation_id: 'c1',
  node_run_id: 'nr_1',
  pipeline_id: 'p1',
  bucket: 'b',
  size: 12,
});

describe('parseLogLine', () => {
  it('splits a node line into sentence, level, fields and identity', () => {
    const parsed = parseLogLine(NODE_LINE);
    expect(parsed.kind).toBe('structured');
    expect(parsed.level).toBe('info');
    expect(parsed.message).toBe('proxy written');
    expect(parsed.location).toBe('handler:42');
    expect(parsed.fields).toEqual({ bucket: 'b', size: 12 });
    expect(parsed.identity).toEqual({
      service: 'node',
      correlation_id: 'c1',
      node_run_id: 'nr_1',
      pipeline_id: 'p1',
    });
  });

  it('keeps the line exactly as written', () => {
    expect(parseLogLine(NODE_LINE).raw).toBe(NODE_LINE);
  });

  it('carries an exception as a stack, one entry per line', () => {
    const parsed = parseLogLine(
      JSON.stringify({
        level: 'ERROR',
        message: 'boom',
        exception_name: 'ValueError',
        exception: 'Traceback (most recent call last):\n  File "a.py", line 1\nValueError: bad',
      })
    );
    expect(parsed.level).toBe('error');
    expect(parsed.exceptionName).toBe('ValueError');
    expect(parsed.stack).toHaveLength(3);
  });

  it('shows a non-string message as its JSON rather than "[object Object]"', () => {
    const parsed = parseLogLine(JSON.stringify({ level: 'INFO', message: { a: 1 } }));
    expect(parsed.message).toBe('{"a":1}');
  });

  it('treats a Lambda runtime line as platform, and reads REPORT measurements', () => {
    const report =
      'REPORT RequestId: abc\tDuration: 12.34 ms\tBilled Duration: 13 ms\tMax Memory Used: 90 MB';
    const parsed = parseLogLine(report);
    expect(parsed.kind).toBe('platform');
    expect(parsed.platformEvent).toBe('REPORT');
    expect(parsed.platformMetrics).toEqual([
      { name: 'Duration', value: '12.34 ms' },
      { name: 'Billed Duration', value: '13 ms' },
      { name: 'Max Memory Used', value: '90 MB' },
    ]);
    expect(parseLogLine('START RequestId: abc Version: $LATEST').kind).toBe('platform');
    expect(parseLogLine('END RequestId: abc').platformEvent).toBe('END');
  });

  it('does not mistake a sentence that starts with a runtime word for a runtime line', () => {
    expect(parseLogLine('ENDPOINT unreachable').kind).toBe('text');
    expect(parseLogLine('Started upload').kind).toBe('text');
  });

  it('recognises embedded metrics as metrics, not as a log sentence', () => {
    const parsed = parseLogLine(
      JSON.stringify({ _aws: { Timestamp: 1, CloudWatchMetrics: [] }, Duration: 5 })
    );
    expect(parsed.kind).toBe('metrics');
    expect(parsed.fields).toEqual({ Duration: 5 });
  });

  it('falls back to text for anything it cannot read, and never throws', () => {
    for (const input of ['plain words', '{not json', '[1,2,3]', '"a string"', '', '   ', 'null']) {
      const parsed = parseLogLine(input);
      expect(parsed.kind).toBe('text');
      expect(parsed.raw).toBe(input);
    }
  });

  it('does not throw on a null or undefined line', () => {
    expect(() => parseLogLine(undefined as unknown as string)).not.toThrow();
    expect(() => parseLogLine(null as unknown as string)).not.toThrow();
  });
});

describe('splitLogEvent', () => {
  // The shape seen on a deployed stack: one CloudWatch event, two JSON records.
  const WARNING = JSON.stringify({
    level: 'WARNING',
    location: '_put_entry_checked:567',
    message: 'Lineage publish attempt 1/3 failed (Throttling: Failed); retrying',
  });
  const ERROR = JSON.stringify({
    level: 'ERROR',
    message: 'Node failed',
    exception_name: 'UnsupportedModelFormatError',
  });

  it('splits two records glued together with nothing between them (the shape dev4 returned)', () => {
    expect(splitLogEvent(`${WARNING}${ERROR}`)).toEqual([WARNING, ERROR]);
    expect(splitLogEvent(`${WARNING}${ERROR}`).map((m) => parseLogLine(m).level)).toEqual([
      'warning',
      'error',
    ]);
  });

  it('is not fooled by braces inside string values', () => {
    const tricky = JSON.stringify({ level: 'INFO', message: 'a } and { and "}{" inside' });
    expect(splitLogEvent(`${tricky}${ERROR}`)).toEqual([tricky, ERROR]);
    expect(splitLogEvent(tricky)).toEqual([tricky]);
  });

  it('does not split when something other than whitespace sits between records', () => {
    const joined = `${WARNING} trailing words ${ERROR}`;
    expect(splitLogEvent(joined)).toEqual([joined]);
  });

  it('does not split an unbalanced event', () => {
    const cut = `${WARNING}{"level": "ERROR"`;
    expect(splitLogEvent(cut)).toEqual([cut]);
  });

  it('splits an event holding one JSON record per line into those records', () => {
    expect(splitLogEvent(`${WARNING}\n${ERROR}\n`)).toEqual([WARNING, ERROR]);
    // …so each parses on its own, with its own level.
    expect(splitLogEvent(`${WARNING}\n${ERROR}`).map((m) => parseLogLine(m).level)).toEqual([
      'warning',
      'error',
    ]);
  });

  it('leaves a single-line event as it is', () => {
    expect(splitLogEvent(WARNING)).toEqual([WARNING]);
    expect(splitLogEvent('plain words')).toEqual(['plain words']);
  });

  it('does not split a plain-text traceback that spans lines', () => {
    const trace = 'Traceback (most recent call last):\n  File "a.py", line 1\nValueError: bad';
    expect(splitLogEvent(trace)).toEqual([trace]);
  });

  it('does not split when only some lines are JSON objects', () => {
    const mixed = `${WARNING}\nnot json`;
    expect(splitLogEvent(mixed)).toEqual([mixed]);
    // A JSON array or scalar on a line is not a record either.
    expect(splitLogEvent(`${WARNING}\n[1,2]`)).toEqual([`${WARNING}\n[1,2]`]);
  });

  it('does not split a pretty-printed object across its own lines', () => {
    const pretty = JSON.stringify({ level: 'INFO', message: 'x' }, null, 2);
    expect(splitLogEvent(pretty)).toEqual([pretty]);
  });

  it('never throws on empty or missing input', () => {
    expect(splitLogEvent('')).toEqual(['']);
    expect(() => splitLogEvent(undefined as unknown as string)).not.toThrow();
  });
});

describe('normalizeLogLevel', () => {
  it('folds the spellings services use onto four filterable levels', () => {
    expect(normalizeLogLevel('CRITICAL')).toBe('error');
    expect(normalizeLogLevel('FATAL')).toBe('error');
    expect(normalizeLogLevel('warn')).toBe('warning');
    expect(normalizeLogLevel('WARNING')).toBe('warning');
    expect(normalizeLogLevel('Notice')).toBe('info');
    expect(normalizeLogLevel('TRACE')).toBe('debug');
  });

  it('calls an unreadable level unknown, not info', () => {
    expect(normalizeLogLevel('LOUD')).toBe('unknown');
    expect(normalizeLogLevel(undefined)).toBe('unknown');
    expect(normalizeLogLevel(5)).toBe('unknown');
  });
});

describe('countLogLevels', () => {
  it('counts each level once, including the lines it could not place', () => {
    const lines = [
      parseLogLine(NODE_LINE),
      parseLogLine(JSON.stringify({ level: 'ERROR', message: 'x' })),
      parseLogLine('plain'),
    ];
    expect(countLogLevels(lines)).toEqual({ error: 1, warning: 0, info: 1, debug: 0, unknown: 1 });
  });
});

describe('log time', () => {
  it('writes UTC as HH:MM:SS.mmm', () => {
    expect(formatLogTime(0, 'utc')).toBe('00:00:00.000');
    expect(formatLogTime(Date.UTC(2026, 0, 1, 13, 5, 9, 7), 'utc')).toBe('13:05:09.007');
  });

  it("writes local time in the reader's zone, not UTC", () => {
    // The suite pins TZ to America/New_York, which is behind UTC in January.
    expect(formatLogTime(Date.UTC(2026, 0, 1, 12, 0, 0, 0), 'local')).toBe('07:00:00.000');
  });

  it('does not invent a time for a missing or unreadable one', () => {
    expect(formatLogTime(null, 'utc')).toBe('—');
    expect(formatLogTime(undefined, 'local')).toBe('—');
    expect(formatLogTime(Number.NaN, 'utc')).toBe('—');
    expect(formatLogInstant(null)).toBeNull();
    expect(formatLogInstant(0)).toBe('1970-01-01T00:00:00.000Z');
  });
});
