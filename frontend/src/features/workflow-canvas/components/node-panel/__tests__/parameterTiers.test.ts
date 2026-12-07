/**
 * Parameter tiers: derived, hidden, facts, Must set and Pre-filled, sections and
 * Other options, group children, and versions without the new keys.
 */

import { describe, it, expect } from 'vitest';
import type { GroupFieldDescriptor, NodeFieldDescriptor } from '../../../api/nodeTypes';
import {
  OTHER_GROUP,
  REQUIRED_GROUP,
  assignChildTiers,
  assignTiers,
  groupHasMissingChild,
  isEmptyValue,
} from '../parameterTiers';

const p = (descriptor: Partial<NodeFieldDescriptor> & { name: string }): NodeFieldDescriptor =>
  ({ type: 'text', label: descriptor.name, required: false, ...descriptor }) as NodeFieldDescriptor;

// Generate Embeddings 2.0.0, abridged.
const GE: NodeFieldDescriptor[] = [
  p({ name: 'model', type: 'model_reference', required: true, default: { kind: 'providerModel' } }),
  p({ name: 'modality', type: 'select', required: true, default: 'image' }),
  p({
    name: 'execution',
    type: 'select',
    derived: {
      rules: [
        {
          when: { field: 'modality', equals: 'text' },
          value: 'sync',
          reason: 'Text answers inline',
        },
      ],
      otherwise: { value: 'async', reason: 'Runs as a job' },
      shownUnder: 'modality',
    },
  }),
  p({
    name: 'text',
    type: 'textarea',
    section: 'input',
    requiredWhen: { field: 'modality', equals: 'text' },
    appliesWhen: { field: 'modality', equals: 'text' },
    notApplicableReason: 'Only for Text',
  }),
  p({ name: 'assetId', section: 'input' }),
  p({
    name: 'fusedEmbedding',
    type: 'boolean',
    section: 'vectors',
    default: false,
    appliesWhen: { field: 'modality', in: ['video', 'audio'] },
    notApplicableReason: 'Video and audio only',
  }),
  p({ name: 'dimension', type: 'number', section: 'vectors', default: 512 }),
  p({ name: 'legacy', section: 'no_such_section' }),
  p({ name: 'trigger_payload', inputMode: 'wired' }),
];

const SECTIONS = [
  { id: 'input', title: 'What to embed' },
  { id: 'vectors', title: 'Vectors' },
];

describe('assignTiers', () => {
  it('places a derived parameter as a line under its shownUnder box', () => {
    const { placements } = assignTiers(GE, { modality: 'text' }, { sections: SECTIONS });
    expect(placements.get('execution')).toEqual({
      kind: 'derived',
      shownUnder: 'modality',
      value: 'sync',
      reason: 'Text answers inline',
    });
  });

  it('marks required parameters Pre-filled when they have a default', () => {
    const { placements } = assignTiers(GE, { modality: 'image', model: { kind: 'providerModel' } });
    expect(placements.get('modality')).toEqual({
      kind: 'required',
      tier: 'pre-filled',
      conditional: false,
      satisfied: true,
    });
  });

  it('makes Text a conditional Must set when Modality is Text, unsatisfied while empty', () => {
    const empty = assignTiers(GE, { modality: 'text', text: '  ' }, { sections: SECTIONS });
    expect(empty.placements.get('text')).toEqual({
      kind: 'required',
      tier: 'must-set',
      conditional: true,
      satisfied: false,
    });
    expect(empty.groups[0]).toEqual({
      id: REQUIRED_GROUP,
      title: null,
      names: ['model', 'modality', 'text'],
    });
    const set = assignTiers(GE, { modality: 'text', text: 'hello' }, { sections: SECTIONS });
    expect(set.placements.get('text')).toMatchObject({ kind: 'required', satisfied: true });
  });

  it('makes a parameter that does not apply a Fixed fact in its section, with its reason', () => {
    const { placements } = assignTiers(GE, { modality: 'image' }, { sections: SECTIONS });
    expect(placements.get('text')).toEqual({
      kind: 'fact',
      group: 'input',
      source: 'applies_when',
      reason: 'Only for Text',
    });
    expect(placements.get('fusedEmbedding')).toMatchObject({ kind: 'fact', group: 'vectors' });
  });

  it('places an external fact (a model capability) as a Fixed fact', () => {
    const { placements } = assignTiers(
      GE,
      { modality: 'video' },
      {
        sections: SECTIONS,
        externalFacts: new Map([['dimension', '512 · Set by Marengo Embed 3.0']]),
      }
    );
    expect(placements.get('dimension')).toEqual({
      kind: 'fact',
      group: 'vectors',
      source: 'external',
      reason: '512 · Set by Marengo Embed 3.0',
    });
  });

  it('lists Required, the declared sections in order, then Other options; drops wired parameters', () => {
    const { groups, placements } = assignTiers(GE, { modality: 'video' }, { sections: SECTIONS });
    expect(groups.map((g) => g.id)).toEqual([REQUIRED_GROUP, 'input', 'vectors', OTHER_GROUP]);
    expect(groups[1]).toEqual({ id: 'input', title: 'What to embed', names: ['text', 'assetId'] });
    expect(groups[3].names).toEqual(['legacy']); // an undeclared section falls into Other options
    expect(placements.has('trigger_payload')).toBe(false);
  });

  it('puts every optional field in Other options for a version with no sections', () => {
    const { groups } = assignTiers(GE, { modality: 'video' });
    expect(groups.map((g) => g.id)).toEqual([REQUIRED_GROUP, OTHER_GROUP]);
  });

  it('hides a visible_when parameter whose predicate fails, as today', () => {
    const old = [
      p({ name: 'mode', type: 'select', default: 'a' }),
      p({ name: 'detail', visibleWhen: { field: 'mode', equals: 'b' } }),
    ];
    expect(assignTiers(old, {}).placements.get('detail')).toEqual({ kind: 'hidden' });
    expect(assignTiers(old, { mode: 'b' }).placements.get('detail')).toEqual({
      kind: 'optional',
      group: OTHER_GROUP,
    });
  });

  it('ignores a malformed condition instead of failing', () => {
    const broken = [p({ name: 'x', appliesWhen: { bogus: true }, requiredWhen: 'nope' })];
    expect(assignTiers(broken, {}).placements.get('x')).toEqual({
      kind: 'optional',
      group: OTHER_GROUP,
    });
  });
});

describe('group children', () => {
  const processor: GroupFieldDescriptor = {
    name: 'processor',
    type: 'group',
    label: 'Processor',
    required: true,
    children: [
      p({ name: 'node_instance_id', required: true }),
      p({ name: 'mode', type: 'select', default: 'fixed' }),
      p({ name: 'duration', type: 'number', requiredWhen: { field: 'mode', equals: 'fixed' } }),
    ],
  };

  it('evaluates child rules against the group value object', () => {
    const placements = assignChildTiers(processor, { node_instance_id: 'n1' });
    expect(placements.get('duration')).toMatchObject({
      kind: 'required',
      conditional: true,
      satisfied: false,
    });
    const dynamic = assignChildTiers(processor, { node_instance_id: 'n1', mode: 'dynamic' });
    expect(dynamic.get('duration')).toEqual({ kind: 'optional', group: OTHER_GROUP });
  });

  it('marks a required group Must set while a required child is empty', () => {
    expect(groupHasMissingChild(processor, {})).toBe(true);
    expect(groupHasMissingChild(processor, { node_instance_id: 'n1', duration: 6 })).toBe(false);
    const { placements } = assignTiers([processor], { processor: { mode: 'dynamic' } });
    expect(placements.get('processor')).toMatchObject({ kind: 'required', satisfied: false });
  });
});

describe('isEmptyValue', () => {
  it.each([
    [undefined, true],
    [null, true],
    ['', true],
    ['   ', true],
    [[], true],
    ['x', false],
    [0, false],
    [false, false],
    [{}, false],
  ])('%j → %s', (value, expected) => {
    expect(isEmptyValue(value)).toBe(expected);
  });
});
