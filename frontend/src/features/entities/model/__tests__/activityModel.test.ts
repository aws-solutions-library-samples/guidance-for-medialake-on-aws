/**
 * Activity readability rules: sentences, grouping, Trash cues.
 */

import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';
import type { ActivityItem } from '../../api/lifecycle';
import type { Entity } from '../../types';
import {
  KIND_KEY,
  UNKNOWN_KIND_KEY,
  actorOf,
  daysUntil,
  dedupeById,
  filterTrash,
  groupActivity,
  relatedLabels,
  sentenceFor,
} from '../activityModel';

let seq = 0;
function row(overrides: Partial<ActivityItem> = {}): ActivityItem {
  seq += 1;
  return {
    activityId: `op-${seq}#e1`,
    operationId: `op-${seq}`,
    entityId: 'e1',
    kind: 'relationship.added',
    role: 'primary',
    occurredAt: `2026-11-17T00:00:${String(60 - seq).padStart(2, '0')}.000000Z`,
    actor: { type: 'user', id: 'u-1' },
    ...overrides,
  };
}

const pipelineRow = (runId: string, kind = 'relationship.added') =>
  row({
    kind,
    runId,
    actor: { type: 'service', id: 'pipeline-node' },
    provenance: { writerRun: { executionId: runId, pipeline: { nameAtWrite: 'News interview' } } },
  });

describe('actorOf', () => {
  it('names the pipeline and step, the caller as you, and a removed person as former', () => {
    const resolve = (id: string) => (id === 'u-2' ? 'Maria Ruiz' : '');
    expect(actorOf(row(), 'u-1', resolve)).toEqual({ kind: 'you' });
    expect(actorOf(row({ actor: { type: 'user', id: 'u-2' } }), 'u-1', resolve)).toEqual({
      kind: 'person',
      name: 'Maria Ruiz',
    });
    expect(actorOf(row({ actor: { type: 'user', id: 'gone' } }), 'u-1', resolve).name).toBe('');
    const step = row({
      provenance: {
        writerRun: {
          pipeline: { nameAtWrite: 'News interview' },
          node: { id: 'materialize_graph' },
        },
      },
    });
    expect(actorOf(step, 'u-1', resolve)).toEqual({
      kind: 'pipeline',
      name: 'News interview',
      step: 'materialize_graph',
    });
  });
});

describe('sentenceFor', () => {
  it('uses one literal key per kind and fills its values', () => {
    const s = sentenceFor(
      row({
        kind: 'entity.updated',
        changedFields: ['name', 'aliases'],
        fromVersion: 3,
        toVersion: 4,
      }),
      ''
    );
    expect(s.key).toBe(KIND_KEY['entity.updated']);
    expect(s.values).toMatchObject({ fields: 'name, aliases', from: 3, to: 4 });
    const link = sentenceFor(
      row({
        details: { relationshipType: 'interviewee' },
        related: [{ kind: 'entity', id: 'e2' }],
      }),
      'Finance Minister'
    );
    expect(link.values).toMatchObject({
      related: 'Finance Minister',
      relationshipType: 'interviewee',
    });
  });

  it('falls back to a generic sentence for a kind this build does not know', () => {
    expect(sentenceFor(row({ kind: 'future.kind' }), '').key).toBe(UNKNOWN_KIND_KEY);
  });

  it('omits the version for a metadata write to an unversioned namespace', () => {
    const unversioned = sentenceFor(
      row({ kind: 'metadata.written', namespace: 'summaryStatus' }),
      ''
    );
    expect(unversioned.key).toBe('ACTIVITY.KIND_METADATA_WRITTEN_UNVERSIONED');
    expect(unversioned.values).not.toHaveProperty('version');
    const nullVersion = sentenceFor(
      row({ kind: 'metadata.written', namespace: 'summaryStatus', details: { version: null } }),
      ''
    );
    expect(nullVersion.key).toBe('ACTIVITY.KIND_METADATA_WRITTEN_UNVERSIONED');
    const versioned = sentenceFor(
      row({ kind: 'metadata.written', namespace: 'summaryStatus', toVersion: 4 }),
      ''
    );
    expect(versioned.key).toBe(KIND_KEY['metadata.written']);
    expect(versioned.values).toMatchObject({ namespace: 'summaryStatus', version: 4 });
  });

  it('uses a no-fields sentence for a revision that changed no field', () => {
    const s = sentenceFor(row({ kind: 'entity.updated', fromVersion: 3, toVersion: 4 }), '');
    expect(s.key).toBe('ACTIVITY.KIND_ENTITY_UPDATED_NO_FIELDS');
    expect(s.values).toMatchObject({ to: 4 });
  });

  it('leaves no unfilled placeholder in the EN or FR sentence', () => {
    const rows = [
      row({ kind: 'metadata.written', namespace: 'summaryStatus' }),
      row({ kind: 'metadata.written', namespace: 'summaryStatus', toVersion: 2 }),
      row({ kind: 'entity.updated', fromVersion: 3, toVersion: 4 }),
      row({ kind: 'entity.updated', changedFields: ['name'], fromVersion: 3, toVersion: 4 }),
    ];
    for (const locale of [en, fr]) {
      const activity = (locale as { ACTIVITY: Record<string, string> }).ACTIVITY;
      for (const item of rows) {
        const { key, values } = sentenceFor(item, '');
        const template = activity[key.replace('ACTIVITY.', '')];
        expect(template, key).toBeTypeOf('string');
        const filled = template.replace(/\{\{(\w+)\}\}/g, (m, name: string) =>
          values[name] === undefined ? m : String(values[name])
        );
        expect(filled, `${key}: ${filled}`).not.toContain('{{');
      }
    }
  });
});

describe('relatedLabels', () => {
  it('marks entries without a name or id as placeholders', () => {
    expect(
      relatedLabels([
        { kind: 'entity', id: 'e2', name: 'A' },
        { kind: 'asset', placeholder: true },
        { kind: 'entity' },
      ]).map((l) => l.placeholder)
    ).toEqual([false, true, true]);
  });
});

describe('groupActivity', () => {
  it('collapses one run into a group with a net summary and never collapses people', () => {
    const items = [
      pipelineRow('r1'),
      pipelineRow('r1', 'metadata.written'),
      row(),
      pipelineRow('r1'),
    ];
    const entries = groupActivity(items);
    expect(entries.map((e) => e.type)).toEqual(['group', 'row', 'row']);
    const [group] = entries;
    if (group.type !== 'group') throw new Error('expected a group');
    expect(group.items).toHaveLength(2);
    expect(group.counts).toEqual({ links: 1, metadata: 1 });
  });

  it('repeats a group header with "continued" across a page boundary', () => {
    const items = [pipelineRow('r1'), pipelineRow('r1'), pipelineRow('r1'), pipelineRow('r1')];
    const entries = groupActivity(items, [2]);
    expect(entries).toHaveLength(2);
    expect(entries.map((e) => e.type === 'group' && e.continued)).toEqual([false, true]);
  });
});

describe('dedupeById and daysUntil', () => {
  it('keeps the first copy of a row', () => {
    const a = row();
    expect(dedupeById([a, { ...a }, row()])).toHaveLength(2);
  });

  it('counts whole days, never below zero', () => {
    const now = new Date('2026-11-17T00:00:00Z');
    expect(daysUntil('2026-11-19T12:00:00Z', now)).toBe(3);
    expect(daysUntil('2026-11-10T00:00:00Z', now)).toBe(0);
    expect(daysUntil(undefined, now)).toBeNull();
  });
});

describe('filterTrash', () => {
  const entity = (id: string, type: string, name: string, aliases: string[] = []) =>
    ({ id, entityTypeId: type, name, aliases }) as unknown as Entity;
  const items = [entity('a', 'person', 'Ana Silva', ['AS']), entity('b', 'location', 'Lyon')];

  it('applies the type and name filters, aliases included', () => {
    expect(filterTrash(items, ['person'], '').map((e) => e.id)).toEqual(['a']);
    expect(filterTrash(items, [], 'as').map((e) => e.id)).toEqual(['a']);
    expect(filterTrash(items, [], 'ly').map((e) => e.id)).toEqual(['b']);
  });
});

describe('isEntityWritable', () => {
  it('is false in Trash, while purging and once merged', async () => {
    const { isEntityWritable } = await import('../activityModel');
    expect(isEntityWritable(undefined)).toBe(true);
    expect(isEntityWritable({ status: 'active' } as never)).toBe(true);
    expect(isEntityWritable({ status: 'deleted' } as never)).toBe(false);
    expect(isEntityWritable({ status: 'purging' } as never)).toBe(false);
    expect(isEntityWritable({ status: 'active', lifecycleState: 'merged' } as never)).toBe(false);
  });
});

describe('isPurgeStalled', () => {
  it('flags a running job with no checkpoint for over an hour', async () => {
    const { isPurgeStalled } = await import('../../api/lifecycle');
    const now = Date.parse('2026-11-17T12:00:00Z');
    const job = (status: string, updatedAt?: string) =>
      ({
        entityId: 'e1',
        reason: 'erasure',
        status,
        completedSteps: [],
        stepCounts: {},
        updatedAt,
      }) as never;
    expect(isPurgeStalled(job('in_progress', '2026-11-17T10:30:00Z'), now)).toBe(true);
    expect(isPurgeStalled(job('in_progress', '2026-11-17T11:30:00Z'), now)).toBe(false);
    expect(isPurgeStalled(job('completed', '2026-11-17T01:00:00Z'), now)).toBe(false);
  });
});
