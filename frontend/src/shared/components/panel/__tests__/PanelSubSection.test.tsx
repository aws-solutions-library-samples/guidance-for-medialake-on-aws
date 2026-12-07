/**
 * PanelSubSection — Component Tests
 *
 * Verifies nested expand/collapse behaviour (controlled + uncontrolled),
 * ARIA wiring, and keyboard interaction.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { PanelSubSection } from '../PanelSubSection';

afterEach(() => {
  cleanup();
});

describe('PanelSubSection', () => {
  it('renders the title and children', () => {
    render(
      <PanelSubSection title="Media">
        <p>nested content</p>
      </PanelSubSection>
    );

    expect(screen.getByText('Media')).toBeInTheDocument();
    expect(screen.getByText('nested content')).toBeInTheDocument();
  });

  it('is expanded by default and collapses on click', async () => {
    const user = userEvent.setup();
    render(
      <PanelSubSection title="Media">
        <p>content</p>
      </PanelSubSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-expanded', 'true');

    await user.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'false');
  });

  it('respects defaultExpanded={false}', () => {
    render(
      <PanelSubSection title="Media" defaultExpanded={false}>
        <p>content</p>
      </PanelSubSection>
    );

    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  });

  it('supports controlled mode via isOpen + onToggle', async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    render(
      <PanelSubSection title="Media" isOpen={true} onToggle={onToggle}>
        <p>content</p>
      </PanelSubSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-expanded', 'true');

    await user.click(button);
    expect(onToggle).toHaveBeenCalledTimes(1);
    // Controlled: prop still true, so still expanded
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });

  it('toggles with keyboard', async () => {
    const user = userEvent.setup();
    render(
      <PanelSubSection title="Media">
        <p>content</p>
      </PanelSubSection>
    );

    const button = screen.getByRole('button');
    button.focus();

    await user.keyboard('{Enter}');
    expect(button).toHaveAttribute('aria-expanded', 'false');
  });

  it('wires aria-controls to the nested content id', () => {
    render(
      <PanelSubSection title="Media" id="sub">
        <p>content</p>
      </PanelSubSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-controls', 'sub-subcontent');
    expect(button).toHaveAttribute('id', 'sub-subheading');
  });
});
