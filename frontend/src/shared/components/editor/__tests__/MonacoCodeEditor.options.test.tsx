/**
 * The editor paints no background of its own (the wrapper does), so anything
 * Monaco draws "on the editor background" is see-through. Sticky scroll is one:
 * its pinned lines overlapped the lines scrolling under them.
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/react';

const { editorProps } = vi.hoisted(() => ({
  editorProps: { current: null as null | { options?: Record<string, unknown> } },
}));
vi.mock('@monaco-editor/react', () => ({
  default: (props: { options?: Record<string, unknown> }) => {
    editorProps.current = props;
    return null;
  },
  Editor: (props: { options?: Record<string, unknown> }) => {
    editorProps.current = props;
    return null;
  },
}));

// The real setup loads Monaco itself, which needs a browser jsdom does not give.
vi.mock('../monacoSetup', () => ({ setupMonaco: () => undefined }));

import { MonacoCodeEditor } from '../MonacoCodeEditor';

describe('MonacoCodeEditor options', () => {
  it('turns sticky scroll off, so pinned lines cannot overlap the text', () => {
    render(<MonacoCodeEditor value='{"a": 1}' language="json" height="200px" readOnly />);
    expect(editorProps.current?.options?.stickyScroll).toEqual({ enabled: false });
  });
});
