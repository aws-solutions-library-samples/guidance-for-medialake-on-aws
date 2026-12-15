/**
 * DocumentRenderer — Unit Tests.
 *
 * The contract under test: the renderer is driven ONLY by the document's `kind`,
 * so a document type the client has never heard of still renders something
 * usable instead of a broken viewer. The two failure modes these tests exist to
 * prevent are (a) pushing a binary into a <pre> so it renders as garbage, and
 * (b) rendering an empty box for a document that is simply gone, which reads
 * like the step produced nothing.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

// Stub the shared editor: Monaco is ~2.7 MB and lazy. What matters here is the
// text handed to it and that it is read-only JSON — the JsonEditorField tests
// cover the editor's own wiring.
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: (props: {
    value: string;
    language?: string;
    readOnly?: boolean;
    height?: number | string;
  }) => (
    <div
      data-testid="code-editor"
      data-language={props.language}
      data-readonly={String(props.readOnly)}
      data-height={String(props.height)}
    >
      {props.value}
    </div>
  ),
}));

import { DocumentRenderer } from '../DocumentRenderer';
import { formatBytes, formatStructured, mediaKindFromUrl } from '../stepInspectorModel';
import type { StepDocument } from '../../api/executions';

function doc(overrides: Partial<StepDocument> = {}): StepDocument {
  return {
    role: 'output',
    label: 'Output',
    kind: 'structured',
    uri: 's3://bucket/executions/t/p/e/nodes/n/output.json',
    contentType: 'application/json',
    sizeBytes: 42,
    inline: { ok: true },
    ...overrides,
  };
}

describe('DocumentRenderer', () => {
  it('pretty-prints an inline structured payload in a read-only JSON editor', () => {
    render(<DocumentRenderer document={doc({ inline: { a: 1 } })} />);
    expect(screen.getByTestId('document-json')).toBeInTheDocument();
    const editor = screen.getByTestId('code-editor');
    expect(editor.textContent).toBe('{\n  "a": 1\n}');
    expect(editor).toHaveAttribute('data-language', 'json');
    expect(editor).toHaveAttribute('data-readonly', 'true');
  });

  it('offers copy and download of the masked text on a structured document', () => {
    render(<DocumentRenderer document={doc({ inline: { a: 1, apiKey: 'sk-live' } })} />);
    expect(screen.getByTestId('document-copy')).toBeInTheDocument();
    expect(screen.getByTestId('document-download')).toBeInTheDocument();
    // What is offered for copy is what is shown: the secret is already masked.
    expect(screen.getByTestId('code-editor').textContent).not.toContain('sk-live');
  });

  it('honors a caller maxHeight below the editor floor', () => {
    // The cap must win over the 72px minimum — a caller embedding the
    // renderer in a short well must never get an editor taller than it asked.
    render(<DocumentRenderer document={doc({ inline: { a: 1 } })} maxHeight={40} />);
    const height = Number(screen.getByTestId('code-editor').getAttribute('data-height'));
    expect(height).toBeLessThanOrEqual(40);
  });

  it('renders inline text as text, not as JSON', () => {
    render(
      <DocumentRenderer
        document={doc({ kind: 'text', inline: 'plain body', contentType: 'text/plain' })}
      />
    );
    expect(screen.getByTestId('document-text')).toHaveTextContent('plain body');
    expect(screen.queryByTestId('document-json')).not.toBeInTheDocument();
  });

  it('plays video through the Omakase player surface', () => {
    render(
      <DocumentRenderer
        document={doc({ kind: 'video', inline: undefined, url: 'https://x/v.mp4' })}
      />
    );
    // Video now plays through the shared Omakase engine rather than a native
    // <video>. The library mounts its own <video> into this container at runtime;
    // the meaningful assertion here is that the player surface renders (not the
    // "open in new tab" fallback).
    expect(screen.getByTestId('document-video')).toBeInTheDocument();
  });

  it('plays audio with controls', () => {
    render(
      <DocumentRenderer
        document={doc({ kind: 'audio', inline: undefined, url: 'https://x/a.mp3' })}
      />
    );
    expect(screen.getByTestId('document-audio')).toHaveAttribute('controls');
  });

  it('renders an image with its label as alt text', () => {
    render(
      <DocumentRenderer
        document={doc({
          kind: 'image',
          label: 'Thumbnail',
          inline: undefined,
          url: 'https://x/i.png',
        })}
      />
    );
    expect(screen.getByAltText('Thumbnail')).toBeInTheDocument();
  });

  it('hands an unknown type to the browser instead of guessing a viewer', () => {
    // A PDF lands here on purpose: the browser renders it well natively, and
    // embedding it would mean widening the CSP frame-src policy.
    render(
      <DocumentRenderer
        document={doc({
          kind: 'other',
          contentType: 'application/pdf',
          inline: undefined,
          url: 'https://x/report.pdf',
        })}
      />
    );
    const link = screen.getByTestId('document-open');
    expect(link).toHaveAttribute('href', 'https://x/report.pdf');
    expect(link).toHaveAttribute('target', '_blank');
    // Keeps the presigned URL out of the next page's Referer header.
    expect(link).toHaveAttribute('rel', expect.stringContaining('noreferrer'));
    expect(screen.queryByTestId('document-text')).not.toBeInTheDocument();
  });

  it('offers oversize JSON as a file rather than an empty body', () => {
    render(<DocumentRenderer document={doc({ inline: undefined, url: 'https://x/big.json' })} />);
    expect(screen.getByTestId('document-open')).toBeInTheDocument();
    expect(screen.queryByTestId('document-json')).not.toBeInTheDocument();
  });

  it('says "unavailable" when there is neither a payload nor a URL', () => {
    render(<DocumentRenderer document={doc({ inline: undefined, url: undefined })} />);
    expect(screen.getByTestId('document-unavailable')).toBeInTheDocument();
  });

  it('reports the content type and size', () => {
    render(<DocumentRenderer document={doc({ sizeBytes: 2048 })} />);
    expect(screen.getByTestId('document-content-type')).toHaveTextContent('application/json');
    expect(screen.getByTestId('document-size')).toHaveTextContent('2.0 KB');
  });

  it('masks a secret-looking key even in a document body', () => {
    // Defence in depth: the middleware writes secrets as secret:// references,
    // but a node that stashed a credential elsewhere must not reach the DOM.
    render(<DocumentRenderer document={doc({ inline: { api_key: 'sk-live-123' } })} />);
    const body = screen.getByTestId('document-json').textContent ?? '';
    expect(body).not.toContain('sk-live-123');
    expect(body).toContain('***');
  });
});

describe('formatBytes', () => {
  it('keeps small sizes in bytes so an empty file is visibly empty', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(999)).toBe('999 B');
  });

  it('scales up through the units', () => {
    expect(formatBytes(1024)).toBe('1.0 KB');
    expect(formatBytes(1024 * 1024)).toBe('1.0 MB');
    expect(formatBytes(1024 * 1024 * 1024)).toBe('1.0 GB');
  });

  it('drops the decimal once the number is large enough not to need it', () => {
    expect(formatBytes(1024 * 20)).toBe('20 KB');
  });

  it('returns null for an unknown size rather than "0 B"', () => {
    expect(formatBytes(null)).toBeNull();
    expect(formatBytes(undefined)).toBeNull();
  });
});

describe('formatStructured', () => {
  it('does not render "[object Object]" for an unserializable value', () => {
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(formatStructured(circular)).not.toBe('[object Object]');
  });
});

describe('mediaKindFromUrl', () => {
  it('classifies by extension', () => {
    expect(mediaKindFromUrl('https://cdn/x/a.mp4')).toBe('video');
    expect(mediaKindFromUrl('https://cdn/x/a.MP3')).toBe('audio');
    expect(mediaKindFromUrl('https://cdn/x/a.png')).toBe('image');
    expect(mediaKindFromUrl('https://cdn/x/a.json')).toBe('structured');
    expect(mediaKindFromUrl('https://cdn/x/a.log')).toBe('text');
  });

  it('ignores presigned query parameters when finding the extension', () => {
    // A presigned URL's signature params are full of dots; reading them as the
    // extension would misclassify every signed media URL.
    expect(
      mediaKindFromUrl('https://s3/x/clip.mov?X-Amz-Signature=abc.def&X-Amz-Expires=300')
    ).toBe('video');
  });

  it('returns "other" rather than guessing', () => {
    // Guessing 'video' here is what put still images into an empty <video>
    // player, which reads as a broken asset instead of an unknown type.
    expect(mediaKindFromUrl('https://cdn/x/report.pdf')).toBe('other');
    expect(mediaKindFromUrl('https://cdn/x/noextension')).toBe('other');
    expect(mediaKindFromUrl(undefined)).toBe('other');
    expect(mediaKindFromUrl('')).toBe('other');
  });
});
