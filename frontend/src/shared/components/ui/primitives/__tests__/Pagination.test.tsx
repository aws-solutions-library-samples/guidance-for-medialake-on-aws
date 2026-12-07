/**
 * Unit tests for Pagination custom component.
 *
 * Validates rendering, page navigation, ellipsis for large ranges,
 * active page styling, and disabled prev/next at boundaries.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Pagination } from '../Pagination';

describe('Pagination', () => {
  it('renders nothing when totalPages is 1', () => {
    const { container } = render(
      <Pagination currentPage={1} totalPages={1} onPageChange={vi.fn()} />
    );
    expect(container.querySelector('nav')).toBeNull();
  });

  it('renders prev, next, and page buttons', () => {
    render(<Pagination currentPage={1} totalPages={5} onPageChange={vi.fn()} />);
    expect(screen.getByLabelText('Previous page')).toBeDefined();
    expect(screen.getByLabelText('Next page')).toBeDefined();
    expect(screen.getByLabelText('Page 1')).toBeDefined();
    expect(screen.getByLabelText('Page 5')).toBeDefined();
  });

  it('marks the current page with aria-current', () => {
    render(<Pagination currentPage={3} totalPages={5} onPageChange={vi.fn()} />);
    const activePage = screen.getByLabelText('Page 3');
    expect(activePage.getAttribute('aria-current')).toBe('page');
  });

  it('applies active styling to the current page', () => {
    render(<Pagination currentPage={2} totalPages={5} onPageChange={vi.fn()} />);
    const activePage = screen.getByLabelText('Page 2');
    expect(activePage.className).toContain('bg-[var(--color-primary)]');
    expect(activePage.className).toContain('text-text-on-primary');
  });

  it('applies inactive styling to non-current pages', () => {
    render(<Pagination currentPage={2} totalPages={5} onPageChange={vi.fn()} />);
    const otherPage = screen.getByLabelText('Page 1');
    expect(otherPage.className).toContain('bg-[var(--surface-bg)]');
  });

  it('disables prev button on first page', () => {
    render(<Pagination currentPage={1} totalPages={5} onPageChange={vi.fn()} />);
    const prev = screen.getByLabelText('Previous page');
    expect(prev.hasAttribute('disabled') || prev.getAttribute('aria-disabled') === 'true').toBe(
      true
    );
  });

  it('disables next button on last page', () => {
    render(<Pagination currentPage={5} totalPages={5} onPageChange={vi.fn()} />);
    const next = screen.getByLabelText('Next page');
    expect(next.hasAttribute('disabled') || next.getAttribute('aria-disabled') === 'true').toBe(
      true
    );
  });

  it('calls onPageChange when a page button is clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Pagination currentPage={1} totalPages={5} onPageChange={handler} />);
    await user.click(screen.getByLabelText('Page 3'));
    expect(handler).toHaveBeenCalledWith(3);
  });

  it('calls onPageChange with previous page on prev click', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Pagination currentPage={3} totalPages={5} onPageChange={handler} />);
    await user.click(screen.getByLabelText('Previous page'));
    expect(handler).toHaveBeenCalledWith(2);
  });

  it('calls onPageChange with next page on next click', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Pagination currentPage={3} totalPages={5} onPageChange={handler} />);
    await user.click(screen.getByLabelText('Next page'));
    expect(handler).toHaveBeenCalledWith(4);
  });

  it('shows ellipsis for large page ranges', () => {
    const { container } = render(
      <Pagination currentPage={5} totalPages={20} onPageChange={vi.fn()} />
    );
    const ellipses = container.querySelectorAll('span');
    const ellipsisTexts = Array.from(ellipses).filter((el) => el.textContent === '…');
    expect(ellipsisTexts.length).toBeGreaterThanOrEqual(1);
  });

  it('includes focus-visible ring classes on page buttons', () => {
    render(<Pagination currentPage={1} totalPages={3} onPageChange={vi.fn()} />);
    const page = screen.getByLabelText('Page 1');
    expect(page.className).toContain('focus-visible:ring-2');
  });

  it('accepts custom className', () => {
    const { container } = render(
      <Pagination currentPage={1} totalPages={3} onPageChange={vi.fn()} className="my-pagination" />
    );
    expect(container.querySelector('nav')?.className).toContain('my-pagination');
  });
});
