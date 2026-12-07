/**
 * Placing a subgraph must not leave its internal references pointing at
 * somebody else's nodes.
 *
 * The fixture is the shipped async-job shape — `align-words-submit →
 * wait-for-async-job → align-words` — which appears four times across the
 * shipped pipelines. Before this, duplicating it on the same canvas produced a
 * `collect` that still read `{{nodes.align_submit.output.job_id}}` and so
 * collected the ORIGINAL job, silently.
 */

import { describe, it, expect } from 'vitest';
import { effectiveAlias, reAlias, rewriteReferences } from '../reAlias';
import { extractSubgraph, materialise } from '../clipboard';
import type { WorkflowNode } from '../connectionValidator';

const node = (
  id: string,
  label: string,
  alias: string | undefined,
  fieldValues: Record<string, unknown>
): WorkflowNode =>
  ({
    id,
    type: 'aiNode',
    position: { x: 0, y: 0 },
    data: {
      nodeId: id,
      version: '1.0.0',
      type: id,
      label,
      alias,
      config: {},
      fieldValues,
      status: 'idle',
    },
  }) as unknown as WorkflowNode;

const TRIO = [
  node('n_submit', 'Align Words (submit)', 'align_submit', {
    words: '{{nodes.transcribe.output.asr_words_artifact}}',
  }),
  node('n_wait', 'Wait For Async Job', 'wait_align', {
    job_id: '{{nodes.align_submit.output.job_id}}',
  }),
  node('n_collect', 'Align Words', 'align_words', {
    job: '{{nodes.wait_align.output.job}}',
    // A template with literal text around the reference, and two references in one value.
    note: 'from {{nodes.align_submit.output.job_id}} via {{ nodes.wait_align.output.job }}',
    nested: { deep: ['{{nodes.align_submit.output.region_count}}'] },
  }),
];
const EDGES = [
  { id: 'e1', source: 'n_submit', target: 'n_wait' },
  { id: 'e2', source: 'n_wait', target: 'n_collect' },
];

describe('rewriteReferences', () => {
  const renames = new Map([['proxy', 'proxy_2']]);

  it('rewrites a whole alias and nothing that merely starts with it', () => {
    expect(rewriteReferences('{{nodes.proxy.output.uri}}', renames)).toBe(
      '{{nodes.proxy_2.output.uri}}'
    );
    expect(rewriteReferences('{{nodes.proxy_other.output.uri}}', renames)).toBe(
      '{{nodes.proxy_other.output.uri}}'
    );
  });

  it('preserves spacing inside the braces and walks arrays and objects', () => {
    expect(rewriteReferences('{{ nodes.proxy.output.uri }}', renames)).toBe(
      '{{ nodes.proxy_2.output.uri }}'
    );
    expect(rewriteReferences({ a: ['x', '{{nodes.proxy.output.a}}'], n: 3 }, renames)).toEqual({
      a: ['x', '{{nodes.proxy_2.output.a}}'],
      n: 3,
    });
  });

  it('is the identity with no renames', () => {
    const v = { a: '{{nodes.proxy.output.uri}}' };
    expect(rewriteReferences(v, new Map())).toBe(v);
  });
});

describe('reAlias', () => {
  it('keeps every alias when none collides — a paste into an empty canvas is byte-identical', () => {
    const { nodes, renames } = reAlias(TRIO, []);
    expect(renames.size).toBe(0);
    expect(nodes.map((n) => n.data.alias)).toEqual(['align_submit', 'wait_align', 'align_words']);
    expect(nodes[2].data.fieldValues).toEqual(TRIO[2].data.fieldValues);
  });

  it('renames colliding aliases and rewrites the references between the placed nodes', () => {
    const { nodes, renames } = reAlias(TRIO, ['align_submit', 'wait_align', 'align_words']);
    expect(Object.fromEntries(renames)).toEqual({
      align_submit: 'align_submit_2',
      wait_align: 'wait_align_2',
      align_words: 'align_words_2',
    });
    const collect = nodes[2].data.fieldValues as Record<string, unknown>;
    expect(collect.job).toBe('{{nodes.wait_align_2.output.job}}');
    expect(collect.note).toBe(
      'from {{nodes.align_submit_2.output.job_id}} via {{ nodes.wait_align_2.output.job }}'
    );
    expect(collect.nested).toEqual({ deep: ['{{nodes.align_submit_2.output.region_count}}'] });
  });

  it('leaves references to nodes OUTSIDE the placed set alone', () => {
    const { nodes } = reAlias(TRIO, ['align_submit', 'transcribe']);
    // `transcribe` is not being placed, so the submit keeps reading its real upstream.
    expect((nodes[0].data.fieldValues as Record<string, unknown>).words).toBe(
      '{{nodes.transcribe.output.asr_words_artifact}}'
    );
  });

  it('pins an alias that had been derived from the label', () => {
    const unpinned = node('n', 'Media Info', undefined, {});
    expect(effectiveAlias(unpinned.data)).toBe('media_info');
    const { nodes } = reAlias([unpinned], []);
    expect(nodes[0].data.alias).toBe('media_info');
  });

  it('skips past every taken suffix', () => {
    const { nodes } = reAlias([TRIO[0]], ['align_submit', 'align_submit_2', 'align_submit_3']);
    expect(nodes[0].data.alias).toBe('align_submit_4');
  });
});

describe('materialise — the paste round trip', () => {
  it('a same-canvas duplicate reads from ITSELF, not the original', () => {
    const clip = extractSubgraph(
      TRIO,
      EDGES,
      TRIO.map((n) => n.id)
    );
    let i = 0;
    const { nodes, edges } = materialise(clip, {
      existingLabels: TRIO.map((n) => n.data.label),
      existingAliases: TRIO.map((n) => effectiveAlias(n.data)),
      newId: () => `new_${i++}`,
    });

    expect(nodes.map((n) => n.data.alias)).toEqual([
      'align_submit_2',
      'wait_align_2',
      'align_words_2',
    ]);
    expect((nodes[1].data.fieldValues as Record<string, unknown>).job_id).toBe(
      '{{nodes.align_submit_2.output.job_id}}'
    );
    // Edges follow the new ids, and the labels are still uniquified as before.
    expect(edges.map((e) => [e.source, e.target])).toEqual([
      ['new_0', 'new_1'],
      ['new_1', 'new_2'],
    ]);
    expect(nodes[0].data.label).toBe('Align Words (submit) (2)');
  });

  it('the alias is pinned before the label is uniquified, so "(2)" never leaks into it', () => {
    const unpinned = node('n', 'Audio Proxy', undefined, {});
    const clip = extractSubgraph([unpinned], [], ['n']);
    const { nodes } = materialise(clip, { existingLabels: ['Audio Proxy'], existingAliases: [] });
    expect(nodes[0].data.label).toBe('Audio Proxy (2)');
    expect(nodes[0].data.alias).toBe('audio_proxy');
  });
});
