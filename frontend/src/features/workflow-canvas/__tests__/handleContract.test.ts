/**
 * The client's handle contract: compatibility, refusal reasons, upstream field
 * collection, and the node-level summary.
 *
 * These are the rules a user is asking about when they say "can this output go
 * into that input", so they are tested directly rather than only through a
 * component.
 */

import { describe, it, expect } from 'vitest';
import {
  HANDLE_KINDS,
  KIND_BLURBS,
  explainPorts,
  kindsCompatible,
  needsAndGives,
  portsCompatible,
  primaryKind,
  toPort,
  type PortDescriptor,
} from '../config/handleKinds';
import { collectUpstream } from '../components/ReferencePicker';
import type { NodeData } from '../types';

const port = (over: Partial<PortDescriptor> = {}): PortDescriptor => ({
  name: 'p',
  kinds: ['data'],
  label: 'P',
  ...over,
});

describe('handle kinds', () => {
  it('every kind has a blurb, so the UI never invents its own wording', () => {
    for (const kind of HANDLE_KINDS) {
      expect(KIND_BLURBS[kind]).toBeTruthy();
    }
  });

  it('identical kinds connect; media is a supertype in both directions', () => {
    expect(kindsCompatible('data', 'data')).toBe(true);
    expect(kindsCompatible('media', 'image')).toBe(true);
    expect(kindsCompatible('image', 'media')).toBe(true);
    expect(kindsCompatible('image', 'audio')).toBe(false);
  });

  it('trigger and error connect only to themselves — not even to any', () => {
    expect(kindsCompatible('trigger', 'any')).toBe(false);
    expect(kindsCompatible('any', 'error')).toBe(false);
    expect(kindsCompatible('trigger', 'trigger')).toBe(true);
  });

  it('any connects to every non-exclusive kind', () => {
    expect(kindsCompatible('any', 'data')).toBe(true);
    expect(kindsCompatible('reference', 'any')).toBe(true);
  });

  it('a shape is compared only when BOTH sides declare one', () => {
    const source = port({ kinds: ['data'], shape: 'face_clusters' });
    expect(portsCompatible(source, port({ kinds: ['data'] }))).toBe(true);
    expect(portsCompatible(source, port({ kinds: ['data'], shape: 'face_clusters' }))).toBe(true);
    expect(portsCompatible(source, port({ kinds: ['data'], shape: 'face_tracks' }))).toBe(false);
  });

  it('a multi-kind port connects when ANY pair connects', () => {
    // "the source audio, or a video to take the audio from"
    const target = port({ kinds: ['audio', 'video'], label: 'Source' });
    expect(portsCompatible(port({ kinds: ['video'] }), target)).toBe(true);
    expect(portsCompatible(port({ kinds: ['text'] }), target)).toBe(false);
  });
});

describe('explainPorts — the reason, not just a no', () => {
  it('names both sides on a kind mismatch', () => {
    const r = explainPorts(
      port({ kinds: ['text'], label: 'Transcript' }),
      port({ kinds: ['audio'], label: 'Source Audio' })
    );
    expect(r?.code).toBe('HANDLE_KIND_MISMATCH');
    expect(r?.message).toContain('Source Audio accepts audio');
    expect(r?.message).toContain('Transcript carries text');
  });

  it('explains an exclusive kind', () => {
    const r = explainPorts(
      port({ kinds: ['trigger'], label: 'Trigger' }),
      port({ kinds: ['data'], label: 'Input' })
    );
    expect(r?.code).toBe('HANDLE_KIND_EXCLUSIVE');
    expect(r?.message).toContain('connects only to another trigger');
  });

  it('explains a shape mismatch separately from a kind mismatch', () => {
    const r = explainPorts(
      port({ kinds: ['data'], shape: 'face_tracks', label: 'Tracks' }),
      port({ kinds: ['data'], shape: 'face_clusters', label: 'Clusters' })
    );
    expect(r?.code).toBe('HANDLE_SHAPE_MISMATCH');
    expect(r?.message).toContain('expects face_clusters');
  });

  it('is null when the connection is allowed', () => {
    expect(explainPorts(port({ kinds: ['image'] }), port({ kinds: ['media'] }))).toBeNull();
  });
});

describe('toPort — tolerates a catalog seeded before the contract', () => {
  it('reads kinds and shape when present', () => {
    const p = toPort({ name: 'out', kinds: ['data'], shape: 'manifest', label: 'Out' });
    expect(p.kinds).toEqual(['data']);
    expect(p.shape).toBe('manifest');
  });

  it('falls back to the legacy type list, splitting kind from shape', () => {
    // `derived_types` composes kinds first, then the shape.
    const p = toPort({ name: 'out', types: ['data', 'face_clusters'] });
    expect(p.kinds).toEqual(['data']);
    expect(p.shape).toBe('face_clusters');
  });

  it('reads the canvas HandleConfig shape (id + dataTypes)', () => {
    const p = toPort({ id: 'output', dataTypes: ['audio'], label: 'Normalized' });
    expect(p.name).toBe('output');
    expect(p.kinds).toEqual(['audio']);
  });

  it('defaults to any rather than inventing a kind', () => {
    expect(primaryKind(toPort({ name: 'x' }))).toBe('any');
  });
});

describe('needsAndGives — the node contract in two lines (E)', () => {
  it('summarises inputs and outputs, skipping triggers and error paths', () => {
    const { needs, gives } = needsAndGives(
      [
        port({ kinds: ['audio'], label: 'Source Audio' }),
        port({ kinds: ['trigger'], label: 'Start' }),
      ],
      [
        port({ kinds: ['data'], shape: 'asset_metadata', label: 'Metadata' }),
        port({ kinds: ['error'], label: 'Failure' }),
      ]
    );
    expect(needs).toBe('Source Audio (audio)');
    expect(gives).toBe('Metadata (data: asset_metadata)');
  });

  it('says — when a side has nothing', () => {
    expect(needsAndGives([], []).needs).toBe('—');
  });
});

describe('collectUpstream — only what this node can actually read (A)', () => {
  const node = (
    id: string,
    label: string,
    fields: { path: string }[] = []
  ): { id: string; data: NodeData } => ({
    id,
    data: {
      nodeId: id,
      version: '1.0.0',
      type: id,
      label,
      config: {
        type: id,
        label,
        category: 'flow',
        color: '#000',
        icon: 'box',
        description: '',
        fields: [],
        inputs: [],
        outputs: [
          {
            id: 'out',
            type: 'data',
            label: 'Out',
            dataTypes: ['data'],
            kinds: ['data'],
            outputSchema: fields.map((f) => ({ ...f, type: 'string', description: 'd' })),
          },
        ],
        dynamicOutputs: false,
        defaultDynamicOutputs: undefined,
      },
      fieldValues: {},
      status: 'idle',
    } as unknown as NodeData,
  });

  it('walks backwards, nearest ancestor first, and never offers the node itself or downstream', () => {
    const nodes = [
      node('a', 'A', [{ path: 'asset_id' }]),
      node('b', 'B'),
      node('c', 'C'),
      node('d', 'D'),
    ];
    const edges = [
      { source: 'a', target: 'b' },
      { source: 'b', target: 'c' },
      { source: 'c', target: 'd' },
    ];
    const upstream = collectUpstream('c', nodes, edges);
    expect(upstream.map((u) => u.id)).toEqual(['b', 'a']); // nearest first, 'd' excluded
    expect(upstream.find((u) => u.id === 'a')?.fields.map((f) => f.path)).toEqual(['asset_id']);
  });

  it('marks a producer that declared no fields, rather than hiding it', () => {
    const nodes = [node('a', 'A'), node('b', 'B')];
    const upstream = collectUpstream('b', nodes, [{ source: 'a', target: 'b' }]);
    expect(upstream[0].undeclared).toBe(true);
  });

  it('offers nothing when the node has no ancestors', () => {
    expect(collectUpstream('a', [node('a', 'A')], [])).toEqual([]);
  });
});
