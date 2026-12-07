import { describe, expect, it } from 'vitest';
import { subjectGroup } from '../subjectReferences';

const t = (key: string, opts?: Record<string, unknown>) =>
  opts ? `${key}:${JSON.stringify(opts)}` : key;

describe('subjectGroup — {{subject.*}} in the picker', () => {
  it('is offered only on a node that declares a subject', () => {
    expect(subjectGroup(undefined, t)).toBeNull();
    expect(subjectGroup({ subject: 'none' }, t)).toBeNull();
    expect(subjectGroup({ subject: 'required', accepts: ['source/original'] }, t)).not.toBeNull();
  });

  it('writes {{subject.<accessor>}}, with exactly the accessors the runtime resolves', () => {
    const g = subjectGroup(
      { subject: 'required', accepts: ['proxy/viewing', 'source/original'] },
      t
    )!;
    expect(g.fields.map((f) => f.path)).toEqual([
      'url',
      'uri',
      'assetId',
      'purpose',
      'representationId',
      'structure',
      'componentCount',
    ]);
    expect(g.reference!('url')).toBe('{{subject.url}}');
    expect(g.label).toContain('proxy/viewing, then source/original');
  });
});
