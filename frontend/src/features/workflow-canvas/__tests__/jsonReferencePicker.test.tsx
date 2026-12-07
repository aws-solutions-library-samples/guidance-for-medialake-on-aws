/**
 * The reference picker on JSON parameters.
 *
 * 663 references in the shipped pipelines live in JSON parameters — 600 as the
 * whole value, 63 embedded in an object — and until this the picker offered
 * none of them, while the JSON editor refused a whole-value reference as a
 * parse error, which made every such field uneditable.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { act } from 'react';
import { insideJsonString, jsonInsertion } from '../utils/jsonReferenceInsertion';
import { isWholeReference } from '@/shared/components/editor';

const REF = '{{nodes.audio_proxy.output.proxy.technical}}';

describe('isWholeReference', () => {
  it('recognises one reference, whitespace tolerated', () => {
    expect(isWholeReference(REF)).toBe(true);
    expect(isWholeReference(`  ${REF}\n`)).toBe(true);
    expect(isWholeReference('{{ nodes.a.output.b }}')).toBe(true);
  });
  it('rejects JSON, two references, and non-node expressions', () => {
    expect(isWholeReference('{"a": 1}')).toBe(false);
    expect(isWholeReference(`${REF}${REF}`)).toBe(false);
    expect(isWholeReference('${pipeline_name}')).toBe(false);
  });
});

describe('insideJsonString', () => {
  const text = '{"medialake": "abc", "n": 1}';
  it('knows a string from structure', () => {
    expect(insideJsonString(text, text.indexOf('abc') + 1)).toBe(true);
    expect(insideJsonString(text, text.indexOf('"n"') - 1)).toBe(false);
  });
  it('is not fooled by an escaped quote', () => {
    const t = '{"a": "x\\"y"}';
    expect(insideJsonString(t, t.indexOf('y'))).toBe(true);
  });
});

describe('jsonInsertion — the two shipped shapes', () => {
  it('an empty field becomes the reference (the whole-value shape, 600 of 663)', () => {
    expect(jsonInsertion('', null, REF)).toEqual({ mode: 'replace', text: REF });
    expect(jsonInsertion('  \n', 0, REF)).toEqual({ mode: 'replace', text: REF });
  });

  it('a field that is already one reference is swapped, not appended to', () => {
    expect(jsonInsertion('{{nodes.old.output.x}}', 5, REF)).toEqual({ mode: 'replace', text: REF });
  });

  it('inside a string, the reference goes in as-is (the embedded shape, 63 of 663)', () => {
    const text = '{"medialake": ""}';
    const caret = text.indexOf('""') + 1;
    expect(jsonInsertion(text, caret, REF)).toEqual({ mode: 'insert', text: REF });
  });

  it('outside a string, it is quoted so the JSON still parses', () => {
    const text = '{"medialake": }';
    expect(jsonInsertion(text, text.indexOf('}'), REF)).toEqual({
      mode: 'insert',
      text: `"${REF}"`,
    });
  });

  it('never replaces real JSON because the caret is unknown', () => {
    expect(jsonInsertion('{"keep": true}', null, REF).mode).toBe('insert');
  });
});

// --- The JSON editor accepts a whole-value reference -------------------------

let typed: ((v: string) => void) | undefined;
vi.mock('@/shared/components/editor/CodeEditor', () => ({
  CodeEditor: (p: { onChange?: (v: string) => void }) => {
    typed = p.onChange;
    return null;
  },
}));

describe('JsonEditor', () => {
  it('commits a whole-value reference instead of reporting a parse error', async () => {
    const { JsonEditor } = await import('@/shared/components/editor/JsonEditor');
    const onChange = vi.fn();
    const onParse = vi.fn();
    render(<JsonEditor value={{}} onChange={onChange} onParseErrorChange={onParse} />);
    act(() => typed?.(REF));
    expect(onChange).toHaveBeenLastCalledWith(REF);
    expect(onParse).toHaveBeenLastCalledWith(null);
  });

  it('still reports genuinely broken JSON', async () => {
    const { JsonEditor } = await import('@/shared/components/editor/JsonEditor');
    const onChange = vi.fn();
    const onParse = vi.fn();
    render(<JsonEditor value={{}} onChange={onChange} onParseErrorChange={onParse} />);
    act(() => typed?.('{"a": '));
    expect(onChange).not.toHaveBeenCalled();
    expect(onParse.mock.calls[onParse.mock.calls.length - 1]?.[0]).toBeTruthy();
  });
});

// --- The affordance reaches a JSON field --------------------------------------

describe('the picker appears on a JSON parameter', () => {
  it('renders beside the label when the node has upstream producers', async () => {
    const { JsonEditorField } = await import('../components/fields/JsonEditorField');
    render(
      <JsonEditorField
        label="Technical"
        value={{}}
        onChange={() => {}}
        referenceLabel="Insert a reference"
        upstream={[
          {
            id: 'n',
            alias: 'audio_proxy',
            label: 'Audio Proxy',
            nodeType: 'audio-proxy',
            kindColor: '#000',
            fields: [{ path: 'proxy.technical', type: 'object', description: 'd' }],
            undeclared: false,
          },
        ]}
      />
    );
    const button = screen.getByRole('button', { name: 'Insert a reference' });
    await userEvent.setup().click(button);
    expect(screen.getByText('proxy.technical')).toBeInTheDocument();
  });

  it('is absent when disabled or when nothing is upstream', async () => {
    const { JsonEditorField } = await import('../components/fields/JsonEditorField');
    const { rerender } = render(
      <JsonEditorField
        label="T"
        value={{}}
        onChange={() => {}}
        referenceLabel="Insert a reference"
        upstream={[]}
      />
    );
    expect(screen.queryByRole('button', { name: 'Insert a reference' })).toBeNull();
    rerender(
      <JsonEditorField
        label="T"
        value={{}}
        onChange={() => {}}
        disabled
        referenceLabel="Insert a reference"
        upstream={[
          {
            id: 'n',
            alias: 'a',
            label: 'A',
            nodeType: 'x',
            kindColor: '#000',
            fields: [],
            undeclared: true,
          },
        ]}
      />
    );
    expect(screen.queryByRole('button', { name: 'Insert a reference' })).toBeNull();
  });
});
