/**
 * The Files decks and the provider facts draw a rendition's technical keys by one lookup
 * (`formatOfKey`): the representation's own `technicalFormats` first, then the `technical.*`
 * block of the same name, else the runtime type. The fixtures are small invented maps of the
 * shape a producer writes for a video and an audio asset, with the `technicalFormats` the asset
 * read returns for them (design section 14).
 */
import { describe, expect, it } from 'vitest';
import { formatFieldNumber, formatOfKey, type FieldFormat } from '@/shared/utils/fieldValue';
import { specEntries } from '../deck-utils';
import { providerFactRows } from '../technical-model';

/** What the shipped technical blocks say about the keys they name (type and unit). */
const BLOCKS: ReadonlyMap<string, FieldFormat> = new Map<string, FieldFormat>([
  ['sampleRate', { type: 'integer', unit: 'Hz' }],
  ['channels', { type: 'integer', unit: null }],
  ['codec', { type: 'enum', unit: null }],
  ['width', { type: 'integer', unit: 'px' }],
]);

const bytes = { type: 'integer', unit: 'bytes' } as const;
const plain = { type: 'integer', unit: 'plain' } as const;

/** A video proxy and an analysis rendition, as the asset read carries them. */
const VIDEO_PROXY = {
  technical: {
    codec: 'H264',
    contentType: 'video/mp4',
    durationSeconds: 1334.566,
    fileSizeBytes: 324868364,
    bitrateKbps: 8000,
    resolution: { width: 1920, height: 1080 },
  },
  technicalFormats: {
    durationSeconds: { type: 'number', unit: 'seconds' },
    fileSizeBytes: bytes,
    bitrateKbps: { type: 'integer', unit: 'kbps' },
  },
} as const;

const AUDIO_PROXY = {
  technical: {
    codec: 'mp3',
    format: 'mp3',
    mediaType: 'audio',
    channels: 2,
    sampleRate: 48000,
    sizeBytes: 4128812,
    durationSeconds: 258.04,
    bitRateKbps: 128,
  },
  technicalFormats: {
    channels: plain,
    sampleRate: { type: 'integer', unit: 'Hz' },
    sizeBytes: bytes,
    durationSeconds: { type: 'number', unit: 'seconds' },
    bitRateKbps: { type: 'integer', unit: 'kbps' },
  },
} as const;

const SOURCE = {
  technical: {
    analyzedAt: '2026-01-01T00:00:00Z',
    bytesRead: 16777216,
    componentsProbed: 1,
    s3RangeRequests: 64,
  },
  technicalFormats: {
    bytesRead: bytes,
    componentsProbed: plain,
    s3RangeRequests: plain,
  },
} as const;

const TEXT = {
  technical: { cueCount: 1335, wordCount: 4297, intervalSeconds: 1, sentenceCount: 294 },
  technicalFormats: {
    cueCount: plain,
    wordCount: plain,
    intervalSeconds: { type: 'integer', unit: 'seconds' },
    sentenceCount: plain,
  },
} as const;

const grid = (rep: { technical: object; technicalFormats?: object }) =>
  specEntries(
    rep.technical as Record<string, unknown>,
    [],
    [rep.technicalFormats as Record<string, FieldFormat>, BLOCKS]
  );
const row = (rows: Array<[string, string]>, label: string) =>
  rows.find(([key]) => key === label)?.[1];

describe('a video rendition’s spec grid', () => {
  const rows = grid(VIDEO_PROXY);

  it('draws a declared quantity by its unit', () => {
    expect(row(rows, 'File Size Bytes')).toBe('309.82 MB');
    expect(row(rows, 'Bitrate Kbps')).toBe('8.0 Mbps');
    expect(row(rows, 'Duration Seconds')).toBe(formatFieldNumber(1334.566, 'seconds'));
    expect(row(rows, 'Duration Seconds')).not.toBe('1,334.566');
  });

  it('draws a key nobody declares by its runtime type, and keeps nested groups out', () => {
    expect(row(rows, 'Codec')).toBe('H264');
    expect(row(rows, 'Content Type')).toBe('video/mp4');
    expect(rows.map(([key]) => key)).not.toContain('Resolution');
  });
});

describe('an audio rendition’s spec grid', () => {
  const rows = grid(AUDIO_PROXY);

  it('draws each declared quantity by its unit, digits only for a plain counter', () => {
    expect(row(rows, 'Size Bytes')).toBe('3.94 MB');
    expect(row(rows, 'Bit Rate Kbps')).toBe('128 kbps');
    expect(row(rows, 'Sample Rate')).toBe('48 kHz');
    expect(row(rows, 'Channels')).toBe('2');
  });

  it('draws a text key by runtime type', () => {
    expect(row(rows, 'Format')).toBe('mp3');
    expect(row(rows, 'Media Type')).toBe('audio');
  });
});

describe('what the quantities of the real samples draw', () => {
  it('draws a source probe’s counters and read bytes', () => {
    const rows = grid(SOURCE);
    expect(row(rows, 'Bytes Read')).toBe('16 MB');
    expect(row(rows, 'Components Probed')).toBe('1');
    expect(row(rows, 'S3 Range Requests')).toBe('64');
  });

  it('draws a text rendition’s counters with no digit grouping', () => {
    const rows = grid(TEXT);
    expect(row(rows, 'Cue Count')).toBe('1335');
    expect(row(rows, 'Word Count')).toBe('4297');
    expect(row(rows, 'Sentence Count')).toBe('294');
    expect(row(rows, 'Interval Seconds')).toBe(formatFieldNumber(1, 'seconds'));
  });
});

describe('the lookup order', () => {
  it('lets the representation’s declaration win over a block of the same name', () => {
    const rows = specEntries(
      { sampleRate: 48000 },
      [],
      [{ sampleRate: { type: 'integer', unit: 'plain' } }, BLOCKS]
    );
    expect(rows).toEqual([['Sample Rate', '48000']]);
  });

  it('falls back to the block, then to the runtime type', () => {
    expect(specEntries({ sampleRate: 48000 }, [], [{}, BLOCKS])).toEqual([
      ['Sample Rate', '48 kHz'],
    ]);
    expect(specEntries({ sampleRate: 48000 }, [], [undefined, new Map()])).toEqual([
      ['Sample Rate', '48,000'],
    ]);
    expect(specEntries({ sampleRate: 48000 })).toEqual([['Sample Rate', '48,000']]);
  });

  it('reads a unit outside the closed set as no unit', () => {
    expect(formatOfKey('x', { x: { type: 'integer', unit: 'furlongs' as never } })).toEqual({
      type: 'integer',
      unit: null,
    });
    expect(formatOfKey('x', {})).toBeUndefined();
  });

  it('draws a digits-only string with no declaration as written', () => {
    expect(specEntries({ trackId: '00481' }, [], [{}, BLOCKS])).toEqual([['Track Id', '00481']]);
  });
});

describe('provider facts', () => {
  const facts = { provider: 'probe', schema: 'v1', data: { sampleRate: 48000, bytesRead: 4096 } };

  it('use the same lookup: the rendition’s formats, then the blocks, then runtime type', () => {
    expect(providerFactRows(facts, [{ bytesRead: bytes }, BLOCKS])).toEqual([
      ['Sample Rate', '48 kHz'],
      ['Bytes Read', '4 KB'],
    ]);
    expect(providerFactRows(facts)).toEqual([
      ['Sample Rate', '48,000'],
      ['Bytes Read', '4,096'],
    ]);
  });
});
