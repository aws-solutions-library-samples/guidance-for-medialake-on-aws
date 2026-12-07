/**
 * MarkdownBody — the one markdown renderer.
 *
 * What a reader depends on: relative `.md` links route in-app, `app:` links deep-link
 * (react-markdown's sanitiser would otherwise blank them), external links open in a
 * new tab, `javascript:` is stripped, raw HTML is text, and headings carry the same
 * id the guide's `#anchor` links (and the G12 gate) assume.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MarkdownBody, headingSlug } from '..';

describe('MarkdownBody links', () => {
  it('routes relative markdown links through onNavigate', () => {
    const onNavigate = vi.fn();
    render(
      <MarkdownBody onNavigate={onNavigate}>{'[next](./02-first-pipeline.md#run)'}</MarkdownBody>
    );
    fireEvent.click(screen.getByRole('link', { name: 'next' }));
    expect(onNavigate).toHaveBeenCalledWith('./02-first-pipeline.md#run');
  });

  it('keeps app: links and hands the route to onAppLink', () => {
    const onAppLink = vi.fn();
    render(
      <MarkdownBody onAppLink={onAppLink}>
        {'[open](app:/workflows/templates/pipeline-basics-learning-pack)'}
      </MarkdownBody>
    );
    const link = screen.getByRole('link', { name: 'open' });
    expect(link).toHaveAttribute('href', '/workflows/templates/pipeline-basics-learning-pack');
    fireEvent.click(link);
    expect(onAppLink).toHaveBeenCalledWith('/workflows/templates/pipeline-basics-learning-pack');
  });

  it('opens external links in a new tab without an opener', () => {
    render(<MarkdownBody>{'[aws](https://aws.amazon.com)'}</MarkdownBody>);
    const link = screen.getByRole('link', { name: 'aws' });
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('strips javascript: URLs and shows raw HTML as nothing executable', () => {
    const { container } = render(
      <MarkdownBody>{'[x](javascript:alert(1))\n\n<script>alert(1)</script>'}</MarkdownBody>
    );
    expect(container.querySelector('a')?.getAttribute('href') ?? '').not.toMatch(/javascript/i);
    expect(container.querySelector('script')).toBeNull();
  });
});

describe('MarkdownBody headings', () => {
  it('gives headings GitHub-style ids so #anchor links resolve', () => {
    render(<MarkdownBody>{'## About this guide\n\n### `node.x` — a *typo*'}</MarkdownBody>);
    expect(screen.getByRole('heading', { level: 2 })).toHaveAttribute('id', 'about-this-guide');
    expect(screen.getByRole('heading', { level: 3 })).toHaveAttribute('id', 'nodex-a-typo');
  });

  it('headingSlug agrees with the guide gate on the cases it checks', () => {
    // Same inputs as scripts/extlint/gates_guide.py::_slug would produce.
    expect(headingSlug('Chapter 7 — Connecting pipelines')).toBe('chapter-7-connecting-pipelines');
    expect(headingSlug('  Spaces   and `code`  ')).toBe('spaces-and-code');
  });
});
