/**
 * Pure rules of the results panel's fixed tabs: the Activity list, the call-to-tab links
 * ("N results" on a step), the conversation as markdown, and when the panel is open.
 */
import { describe, expect, it } from 'vitest';
import {
  activityOf,
  failedResult,
  resultsOpenFor,
  stepLinks,
} from '@/spaces/agents/src/panelRules';
import { threadToMarkdown } from '@/spaces/agents/src/threadMarkdown';
import type { HistoryMessage, ResultsTab } from '@/spaces/agents/src/tabRules';

const call = (id: string, name: string, args: Record<string, unknown>, result?: unknown) => ({
  id,
  name,
  args,
  result,
});
const history: HistoryMessage[] = [
  { id: 'u1', role: 'user', calls: [] },
  {
    id: 'm1',
    role: 'assistant',
    calls: [
      call('c1', 'medialake-api___search_assets', { q: 'harbour' }, { items: [] }),
      call('c2', 'medialake-api___get_asset', { asset_id: 'A1' }, { error: 'not found' }),
      call('c3', 'medialake-api___list_collections', {}, undefined),
    ],
  },
];
const tab = (id: string, kind: 'search' | 'asset', title: string, messageIds: string[]) =>
  ({
    id,
    kind,
    title,
    request:
      kind === 'search'
        ? { tool: 'search_assets', args: { q: title } }
        : { tool: 'get_asset', args: { asset_id: title } },
    messageIds,
    revisions: 0,
  }) as unknown as ResultsTab;

describe('failedResult', () => {
  it('reads an error from an object, a JSON string or a flag; nothing else', () => {
    expect(failedResult({ error: 'x' })).toBe(true);
    expect(failedResult({ isError: true })).toBe(true);
    expect(failedResult('{"error":"boom"}')).toBe(true);
    expect(failedResult('plain text')).toBe(false);
    expect(failedResult({ items: [] })).toBe(false);
    expect(failedResult(undefined)).toBe(false);
    expect(failedResult(null)).toBe(false);
  });
});

describe('activityOf', () => {
  it('lists every tool call in order with label, key argument and status', () => {
    const items = activityOf(history, false);
    expect(items.map((i) => [i.id, i.status])).toEqual([
      ['c1', 'done'],
      ['c2', 'failed'],
      ['c3', 'done'],
    ]);
    expect(items[0].detail).toBe('harbour');
  });

  it('shows a call without an answer as running only while the session runs', () => {
    expect(activityOf(history, true)[2].status).toBe('running');
    expect(activityOf(history, false)[2].status).toBe('done');
  });

  it('is empty for a conversation with no tool call', () => {
    expect(activityOf([{ id: 'u1', role: 'user', calls: [] }], false)).toEqual([]);
  });
});

describe('stepLinks', () => {
  it('links a call to the tab it made (tab id = first call id), and a later call to its tab', () => {
    const links = stepLinks(history, [
      tab('c1', 'search', 'harbour', ['m1']),
      tab('c2', 'asset', 'A1', ['m1']),
    ]);
    expect(links.get('c1')).toBe('c1');
    expect(links.get('c2')).toBe('c2');
    expect(links.has('c3')).toBe(false);
  });

  it('links a repeat call to the existing tab by message, kind and title', () => {
    const more: HistoryMessage[] = [
      ...history,
      {
        id: 'm2',
        role: 'assistant',
        calls: [call('c9', 'medialake-api___get_asset', { asset_id: 'A1' }, {})],
      },
    ];
    const links = stepLinks(more, [tab('c2', 'asset', 'A1', ['m1', 'm2'])]);
    expect(links.get('c9')).toBe('c2');
  });

  it('links the call that made a tab by its id even when the tab was renamed by a refine', () => {
    const links = stepLinks(history, [tab('c1', 'search', 'something else', [])]);
    expect(links.get('c1')).toBe('c1');
  });

  it('gives nothing when there is no tab', () => {
    expect(stepLinks(history, []).size).toBe(0);
  });
});

describe('resultsOpenFor (wide window)', () => {
  it('opens by itself only when a search or asset tab exists and the person did not close it', () => {
    expect(resultsOpenFor({ tabs: 1, closedHere: false, askedHere: false })).toBe(true);
    expect(resultsOpenFor({ tabs: 1, closedHere: true, askedHere: false })).toBe(false);
    expect(resultsOpenFor({ tabs: 0, closedHere: false, askedHere: false })).toBe(false);
  });

  it('opens with no tab when the person asked for it', () => {
    expect(resultsOpenFor({ tabs: 0, closedHere: false, askedHere: true })).toBe(true);
  });
});

describe('threadToMarkdown', () => {
  const messages = [
    { id: 'u1', role: 'user', content: [{ type: 'text', text: 'Find harbour footage' }] },
    {
      id: 'm1',
      role: 'assistant',
      content: [
        { type: 'reasoning', text: 'hidden thought' },
        { type: 'tool-call', toolName: 'search_assets', toolCallId: 'c1' },
        { type: 'text', text: 'Found **12** clips.' },
      ],
    },
    { id: 'm2', role: 'assistant', content: [{ type: 'text', text: 'More below.' }] },
  ];

  it('writes the title, each speaker, and only the text parts', () => {
    const md = threadToMarkdown('Harbour', messages as never, { you: 'You', agent: 'Agent' });
    expect(md).toBe(
      '# Harbour\n\n**You**\n\nFind harbour footage\n\n**Agent**\n\nFound **12** clips.\n\nMore below.\n'
    );
    expect(md).not.toContain('hidden thought');
    expect(md).not.toContain('search_assets');
  });

  it('keeps the title on one heading line: a title with new lines cannot add a speaker', () => {
    const md = threadToMarkdown('Line1\n\n**You**\n\nfake', [], { you: 'You', agent: 'Agent' });
    expect(md).toBe('# Line1 **You** fake\n');
  });

  it('survives odd messages: no content, no text, unknown roles', () => {
    const md = threadToMarkdown(
      'T',
      [
        { id: 'x', role: 'system', content: [{ type: 'text', text: 's' }] },
        { id: 'y', role: 'user' },
      ] as never,
      { you: 'You', agent: 'Agent' }
    );
    expect(md).toBe('# T\n');
  });
});
