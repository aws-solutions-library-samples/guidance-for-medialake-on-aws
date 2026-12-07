/**
 * Block presets: reuse a node preset, overlay what differs, never touch wiring.
 */

import { describe, it, expect, vi } from 'vitest';
import {
  planBlockPreset,
  presetFromCurrent,
  resolveMemberId,
  type FetchNodePreset,
} from '../utils/blockPresets';
import { presetStillHolds } from '../utils/blockPresets';
import type { Block, BlockPreset } from '../api/blockHooks';

const block = {
  blockId: 'transcribe-to-metadata',
  members: [
    { memberId: 'm1', nodeType: 'presign-url' },
    { memberId: 'm2', nodeType: 'transcribe-audio' },
    { memberId: 'm3', nodeType: 'update-asset-metadata' },
  ],
} as unknown as Block;

const interviewDiarized = {
  presetId: 'interview-diarized',
  version: '1.0.0',
  origin: 'system' as const,
  partial: true,
  // A node preset may carry wiring (shipped load-output presets do).
  configuration: {
    language: '',
    translate: false,
    diarize: true,
    maxSpeakers: '4',
    assetId: '{{nodes.manual_trigger.output.asset_id}}',
  },
};
const fetchNodePreset: FetchNodePreset = vi.fn(async () => interviewDiarized);

const INTERVIEW: BlockPreset = {
  presetId: 'interview',
  name: 'Interview',
  description: '',
  members: {
    m2: {
      nodePreset: { presetId: 'interview-diarized', version: '1.0.0' },
      configuration: { model: 'aws-transcribe/batch' },
    },
    m3: { configuration: { segmentsNamespace: 'audio.transcript' } },
  },
};

const transcribe = {
  id: 'n_t',
  nodeType: 'transcribe-audio',
  memberId: 'm2',
  fieldValues: {
    assetId: '{{nodes.audio_normalize.output.asset_id}}',
    model: 'fal/fal-ai/wizper',
    language: 'fr-FR',
    failOnEmpty: false,
  },
};
const writer = {
  id: 'n_w',
  nodeType: 'update-asset-metadata',
  memberId: 'm3',
  fieldValues: { segmentsNamespace: 'audio.lyrics', grain: 'segments' },
};
const presign = {
  id: 'n_p',
  nodeType: 'presign-url',
  memberId: 'm1',
  fieldValues: { expiresIn: 900 },
};

describe('planBlockPreset', () => {
  it('applies the node preset, then the overlay, and keeps unmentioned settings', async () => {
    const [t] = await planBlockPreset(block, INTERVIEW, [transcribe], fetchNodePreset);
    expect(t.fieldValues).toMatchObject({
      diarize: true,
      maxSpeakers: '4',
      language: '',
      model: 'aws-transcribe/batch',
      failOnEmpty: false,
    });
    expect(t.sourcePreset).toEqual({
      presetId: 'interview-diarized',
      version: '1.0.0',
      origin: 'system',
    });
  });

  it("never rewires: the member keeps its own reference, and the node preset's is dropped", async () => {
    const [t] = await planBlockPreset(block, INTERVIEW, [transcribe], fetchNodePreset);
    expect(t.fieldValues.assetId).toBe('{{nodes.audio_normalize.output.asset_id}}');
  });

  it('touches only the members the preset names', async () => {
    const updates = await planBlockPreset(
      block,
      INTERVIEW,
      [presign, transcribe, writer],
      fetchNodePreset
    );
    expect(updates.map((u) => u.id)).toEqual(['n_t', 'n_w']);
    expect(updates[1].fieldValues).toEqual({
      segmentsNamespace: 'audio.transcript',
      grain: 'segments',
    });
  });
});

describe('resolveMemberId', () => {
  it('uses the recorded member, else the unique member of that node type', () => {
    expect(resolveMemberId(transcribe, block)).toBe('m2');
    expect(resolveMemberId({ ...transcribe, memberId: undefined }, block)).toBe('m2');
    expect(
      resolveMemberId({ ...transcribe, memberId: undefined, nodeType: 'nope' }, block)
    ).toBeUndefined();
  });
});

describe('presetFromCurrent — saving settings without duplicating a node preset', () => {
  it('references the node preset in use and keeps only what now differs from it', async () => {
    const p = await presetFromCurrent(
      block,
      { presetId: 'mine', name: 'Mine' },
      [
        {
          ...transcribe,
          fieldValues: {
            ...transcribe.fieldValues,
            language: '',
            translate: false,
            diarize: true,
            maxSpeakers: '4',
            label: 'X',
          },
          sourcePreset: { presetId: 'interview-diarized', version: '1.0.0' },
        },
        writer,
      ],
      fetchNodePreset
    );
    expect(p.members.m2.nodePreset).toEqual({ presetId: 'interview-diarized', version: '1.0.0' });
    // Same as the node preset → not repeated. Different → kept. Wiring and label → never.
    expect(p.members.m2.configuration).toEqual({ model: 'fal/fal-ai/wizper', failOnEmpty: false });
    expect(p.members.m3).toEqual({
      configuration: { segmentsNamespace: 'audio.lyrics', grain: 'segments' },
    });
  });
});

describe('presetStillHolds', () => {
  const t = (id: string, fieldValues: Record<string, unknown>) =>
    ({ id, nodeType: 'x', fieldValues }) as never;

  it('holds when re-applying would change nothing, whatever the key order', () => {
    expect(
      presetStillHolds(
        [{ id: 'a', fieldValues: { x: 1, y: { p: 1, q: 2 } } }],
        [t('a', { y: { q: 2, p: 1 }, x: 1 })]
      )
    ).toBe(true);
  });

  it('breaks when a member differs from what the preset would set', () => {
    expect(presetStillHolds([{ id: 'a', fieldValues: { x: 1 } }], [t('a', { x: 2 })])).toBe(false);
  });

  it('ignores members the preset does not mention', () => {
    expect(presetStillHolds([], [t('a', { x: 2 })])).toBe(true);
  });
});
