/**
 * Crumb links navigate inside the app.
 *
 * They used to be plain anchors: a click reloaded the whole app, and the "Search Results"
 * crumb pointed at a bare `/search`, so following it landed on an empty search.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Breadcrumb } from '../Breadcrumb';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

describe('Breadcrumb — crumb links', () => {
  it('hands a plain click to onNavigate instead of reloading', () => {
    const onNavigate = vi.fn();
    render(
      <Breadcrumb context={{ source: 'search' }} assetName="clip.mp4" onNavigate={onNavigate} />
    );
    const link = screen.getByRole('link', { name: 'Search Results' });
    const notPrevented = fireEvent.click(link, { button: 0 });
    expect(notPrevented).toBe(false);
    expect(onNavigate).toHaveBeenCalledWith('/search');
  });

  it('leaves a modified click (new tab) to the browser', () => {
    const onNavigate = vi.fn();
    render(
      <Breadcrumb context={{ source: 'search' }} assetName="clip.mp4" onNavigate={onNavigate} />
    );
    const notPrevented = fireEvent.click(screen.getByRole('link', { name: 'Search Results' }), {
      button: 0,
      metaKey: true,
    });
    expect(notPrevented).toBe(true);
    expect(onNavigate).not.toHaveBeenCalled();
  });
});
