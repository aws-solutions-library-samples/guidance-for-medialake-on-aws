/**
 * The chat shows each generated output once.
 *
 * The runtime does not dedupe. A generation that comes back unfinished and is
 * then read with `get_model_job` yields a keyless part followed by keyed ones,
 * and a re-read yields the same keyed part again. The client shows each
 * `jobId + storageKey` at its first part's place with its latest `jobStatus`;
 * a part without `storageKey` stands for its job until a keyed part arrives.
 */
import { describe, it, expect } from 'vitest';
import {
  generatedMediaSignature,
  indexGeneratedMedia,
  parseSignature,
  viewOf,
  type GeneratedMediaEntry,
} from '../generatedMediaIndex';

const entry = (
  id: string,
  jobId: string,
  jobStatus: string,
  storageKey?: string
): GeneratedMediaEntry => ({ id, jobId, jobStatus, ...(storageKey ? { storageKey } : {}) });

const envelope = (e: GeneratedMediaEntry) => ({
  type: 'data',
  name: 'ml.part',
  data: {
    id: e.id,
    type: 'media.generated',
    version: '1.0.0',
    payload: {
      jobId: e.jobId,
      jobStatus: e.jobStatus,
      toolCallId: 'c',
      sourceAssetIds: [],
      ...(e.storageKey ? { storageKey: e.storageKey } : {}),
    },
  },
});

describe('indexGeneratedMedia', () => {
  it('shows a repeated output once, at its first place, with its latest status', () => {
    const index = indexGeneratedMedia([
      entry('p1', 'j1', 'processing', 'k1'),
      entry('p2', 'j1', 'succeeded', 'k1'),
    ]);
    expect(viewOf(index, entry('p1', 'j1', 'processing', 'k1'))).toEqual({
      show: true,
      jobStatus: 'succeeded',
    });
    expect(viewOf(index, entry('p2', 'j1', 'succeeded', 'k1')).show).toBe(false);
  });

  it('keeps every distinct output of one job', () => {
    const index = indexGeneratedMedia([
      entry('p1', 'j1', 'succeeded', 'k1'),
      entry('p2', 'j1', 'succeeded', 'k2'),
    ]);
    expect(viewOf(index, entry('p1', 'j1', 'succeeded', 'k1')).show).toBe(true);
    expect(viewOf(index, entry('p2', 'j1', 'succeeded', 'k2')).show).toBe(true);
  });

  it('lets a keyless part stand for its job until a keyed part arrives', () => {
    const waiting = indexGeneratedMedia([
      entry('p1', 'j1', 'queued'),
      entry('p2', 'j1', 'processing'),
    ]);
    expect(viewOf(waiting, entry('p1', 'j1', 'queued'))).toEqual({
      show: true,
      jobStatus: 'processing',
    });
    expect(viewOf(waiting, entry('p2', 'j1', 'processing')).show).toBe(false);

    const arrived = indexGeneratedMedia([
      entry('p1', 'j1', 'queued'),
      entry('p3', 'j1', 'succeeded', 'k1'),
    ]);
    expect(viewOf(arrived, entry('p1', 'j1', 'queued')).show).toBe(false);
    expect(viewOf(arrived, entry('p3', 'j1', 'succeeded', 'k1')).show).toBe(true);
  });

  it('shows a part as it is when it is not in the index', () => {
    expect(viewOf(null, entry('p9', 'j9', 'queued'))).toEqual({ show: true, jobStatus: 'queued' });
    expect(viewOf(indexGeneratedMedia([]), entry('p9', 'j9', 'queued')).show).toBe(true);
  });
});

describe('generatedMediaSignature', () => {
  it('reads media.generated data parts from every message, in order, and nothing else', () => {
    const messages = [
      { content: [{ type: 'text', text: 'hi' }, envelope(entry('p1', 'j1', 'queued'))] },
      { content: 'plain' },
      {
        content: [
          { type: 'data', name: 'ml.part', data: { id: 'x', type: 'media.asset', payload: {} } },
          { type: 'tool-call', toolName: 'generate_image', result: { jobId: 'j7' } },
          envelope(entry('p2', 'j1', 'succeeded', 'k1')),
        ],
      },
    ];
    const signature = generatedMediaSignature(messages);
    expect(signature).toBe(generatedMediaSignature(messages));
    expect(parseSignature(signature).map((e) => e.id)).toEqual(['p1', 'p2']);
    expect(parseSignature(signature)[1]).toEqual(entry('p2', 'j1', 'succeeded', 'k1'));
  });
});
