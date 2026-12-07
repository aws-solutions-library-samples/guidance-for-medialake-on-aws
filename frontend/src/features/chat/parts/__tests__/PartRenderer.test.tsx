/** Parts render through the registry, and anything unknown or broken falls back. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('../../runtime/ChatAssetCard', () => ({
  ChatAssetCard: ({ assetId }: { assetId: string }) => <div>asset:{assetId}</div>,
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));

import { PartRenderer } from '../PartRenderer';
import { registerBuiltInParts } from '../builtInParts';
import {
  clearPartRegistry,
  isMessagePart,
  majorOf,
  registerPart,
  resolvePart,
} from '../partRegistry';

const part = (type: string, payload: Record<string, unknown>, version = '1.0.0') => ({
  id: 'p1',
  type,
  version,
  payload,
});

describe('PartRenderer', () => {
  beforeEach(() => {
    clearPartRegistry();
    registerBuiltInParts();
  });

  it('keys renderers by type and major version', () => {
    expect(majorOf('1.4.2')).toBe('1');
    expect(majorOf('nonsense')).toBe('0');
    expect(resolvePart({ type: 'text', version: '1.9.0' })).toBeDefined();
    expect(resolvePart({ type: 'text', version: '2.0.0' })).toBeUndefined();
  });

  it('renders a text part', () => {
    render(<PartRenderer part={part('text', { text: 'hello' })} />);
    expect(screen.getByText('hello')).toBeInTheDocument();
  });

  it('says when content was not recorded', () => {
    render(<PartRenderer part={part('text', { text: '', recorded: false })} />);
    expect(screen.getByText("Content wasn't recorded.")).toBeInTheDocument();
  });

  it('renders an asset part through the asset card', () => {
    render(
      <PartRenderer
        part={part('media.asset', { assetId: 'a-1', title: 'x', mediaType: 'image' })}
      />
    );
    expect(screen.getByText('asset:a-1')).toBeInTheDocument();
  });

  it('falls back for an unknown type', () => {
    render(<PartRenderer part={part('a2ui.surface', {})} />);
    expect(screen.getByRole('note')).toHaveTextContent('a2ui.surface');
  });

  it('falls back for a newer major version', () => {
    render(<PartRenderer part={part('text', { text: 'x' }, '2.0.0')} />);
    expect(screen.getByRole('note')).toBeInTheDocument();
  });

  it('contains a renderer that throws', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    registerPart('boom', 1, () => {
      throw new Error('bad payload');
    });
    render(
      <div>
        <PartRenderer part={part('boom', {})} />
        <span>after</span>
      </div>
    );
    expect(screen.getByRole('note')).toHaveTextContent('boom');
    expect(screen.getByText('after')).toBeInTheDocument();
  });

  it('recognises a part envelope', () => {
    expect(isMessagePart(part('text', {}))).toBe(true);
    expect(isMessagePart({ type: 'text' })).toBe(false);
    expect(isMessagePart(null)).toBe(false);
  });
});
