/**
 * The picker inserts a reference once per click, and APPENDS.
 *
 * Appending is deliberate — a parameter is often a template with literal text
 * around the reference — and it is worth pinning, because it also means clicking
 * a field whose reference the parameter already holds produces it twice. That
 * looked like a double-fire when first seen in a test deployment; the field simply already
 * contained the value.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ReferencePicker, collectUpstream, type UpstreamNode } from '../components/ReferencePicker';

const UPSTREAM: UpstreamNode[] = [
  {
    id: 'n_proxy',
    alias: 'audio_proxy',
    label: 'Audio Proxy',
    nodeType: 'audio-proxy',
    kindColor: '#38bdf8',
    fields: [
      { path: 'asset_id', type: 'string', description: 'The asset this ran on' },
      { path: 'proxy.uri', type: 'string', description: 'Where the proxy landed' },
    ],
    undeclared: false,
  },
];

describe('ReferencePicker', () => {
  it('calls onInsert exactly once per click, with the full reference', async () => {
    const user = userEvent.setup();
    const onInsert = vi.fn();
    render(<ReferencePicker upstream={UPSTREAM} onInsert={onInsert} onClose={vi.fn()} />);

    await user.click(screen.getByText('asset_id'));

    expect(onInsert).toHaveBeenCalledTimes(1);
    expect(onInsert).toHaveBeenCalledWith('{{nodes.audio_proxy.output.asset_id}}');
  });

  it('lists the field type beside the path, so a choice can be checked', () => {
    render(<ReferencePicker upstream={UPSTREAM} onInsert={vi.fn()} onClose={vi.fn()} />);
    expect(screen.getByText('proxy.uri')).toBeInTheDocument();
    expect(screen.getAllByText('string').length).toBe(2);
  });

  it('explains a producer that has declared nothing', () => {
    render(
      <ReferencePicker
        upstream={[{ ...UPSTREAM[0], fields: [], undeclared: true }]}
        onInsert={vi.fn()}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByText(/has not declared its output fields/i)).toBeInTheDocument();
  });

  it('filters to the searched path', async () => {
    const user = userEvent.setup();
    render(<ReferencePicker upstream={UPSTREAM} onInsert={vi.fn()} onClose={vi.fn()} />);

    await user.type(screen.getByRole('textbox'), 'proxy');

    expect(screen.getByText('proxy.uri')).toBeInTheDocument();
    expect(screen.queryByText('asset_id')).not.toBeInTheDocument();
  });
});

describe('ReferencePicker — copy', () => {
  it('copies the reference without inserting it', async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    const onInsert = vi.fn();
    render(<ReferencePicker upstream={UPSTREAM} onInsert={onInsert} onClose={vi.fn()} />);

    await user.click(
      screen.getByRole('button', {
        name: /Copy reference \{\{nodes\.audio_proxy\.output\.proxy\.uri\}\}/,
      })
    );

    expect(writeText).toHaveBeenCalledWith('{{nodes.audio_proxy.output.proxy.uri}}');
    expect(onInsert).not.toHaveBeenCalled();
  });
});

describe('collectUpstream — sibling handles', () => {
  it('lists a path once when two handles of one node declare it', () => {
    const field = { path: 'asset_id', type: 'string', description: 'The asset' };
    const out = (id: string) => ({
      id,
      label: id,
      type: 'data',
      dataTypes: ['data'],
      kinds: ['data'],
      outputSchema: [field],
    });
    const nodes = [
      {
        id: 'up',
        data: { label: 'Up', alias: 'up', config: { outputs: [out('proxy'), out('thumbnail')] } },
      },
      { id: 'me', data: { label: 'Me', config: { outputs: [] } } },
    ];
    const [row] = collectUpstream('me', nodes as never, [{ source: 'up', target: 'me' }]);
    expect(row.fields.map((f) => f.path)).toEqual(['asset_id']);
  });
});

describe('ReferencePicker — the run\u2019s subject', () => {
  it('inserts {{subject.url}}, not a nodes reference', async () => {
    const user = userEvent.setup();
    const onInsert = vi.fn();
    const { subjectGroup } = await import('../utils/subjectReferences');
    const subject = subjectGroup({ subject: 'required', accepts: ['proxy/viewing'] }, (k) => k)!;
    render(
      <ReferencePicker upstream={[subject, ...UPSTREAM]} onInsert={onInsert} onClose={vi.fn()} />
    );
    await user.click(screen.getByText('url'));
    expect(onInsert).toHaveBeenCalledWith('{{subject.url}}');
  });
});
