/**
 * PanelSection — Component Tests
 *
 * Verifies expand/collapse behaviour (controlled + uncontrolled), ARIA wiring,
 * keyboard interaction, GPU-only chevron animation, and nested styling.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { PanelSection } from '../PanelSection';

afterEach(() => {
  cleanup();
});

describe('PanelSection', () => {
  it('renders the title and children', () => {
    render(
      <PanelSection title="File Information">
        <p>body content</p>
      </PanelSection>
    );

    expect(screen.getByText('File Information')).toBeInTheDocument();
    expect(screen.getByText('body content')).toBeInTheDocument();
  });

  it('is expanded by default', () => {
    render(
      <PanelSection title="Section">
        <p>content</p>
      </PanelSection>
    );

    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
  });

  it('respects defaultExpanded={false}', () => {
    render(
      <PanelSection title="Section" defaultExpanded={false}>
        <p>content</p>
      </PanelSection>
    );

    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  });

  it('toggles when clicked (uncontrolled)', async () => {
    const user = userEvent.setup();
    render(
      <PanelSection title="Section">
        <p>content</p>
      </PanelSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-expanded', 'true');

    await user.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'false');

    await user.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });

  it('toggles with Enter and Space keys', async () => {
    const user = userEvent.setup();
    render(
      <PanelSection title="Section">
        <p>content</p>
      </PanelSection>
    );

    const button = screen.getByRole('button');
    button.focus();

    await user.keyboard('{Enter}');
    expect(button).toHaveAttribute('aria-expanded', 'false');

    await user.keyboard(' ');
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });

  it('supports controlled mode via isOpen + onToggle', async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    const { rerender } = render(
      <PanelSection title="Section" isOpen={false} onToggle={onToggle}>
        <p>content</p>
      </PanelSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-expanded', 'false');

    await user.click(button);
    expect(onToggle).toHaveBeenCalledTimes(1);
    // Controlled: state does not change until parent updates the prop
    expect(button).toHaveAttribute('aria-expanded', 'false');

    rerender(
      <PanelSection title="Section" isOpen={true} onToggle={onToggle}>
        <p>content</p>
      </PanelSection>
    );
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
  });

  it('wires aria-controls to the content region id', () => {
    render(
      <PanelSection title="Section" id="my-section">
        <p>content</p>
      </PanelSection>
    );

    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-controls', 'my-section-content');
    expect(button).toHaveAttribute('id', 'my-section-heading');
    expect(document.getElementById('my-section-content')).toBeInTheDocument();
  });

  it('renders an optional description', () => {
    render(
      <PanelSection title="Section" description="Extra context">
        <p>content</p>
      </PanelSection>
    );

    expect(screen.getByText('Extra context')).toBeInTheDocument();
  });

  it('rotates the chevron via transform when expanded', () => {
    const { container } = render(
      <PanelSection title="Section">
        <p>content</p>
      </PanelSection>
    );

    // Chevron carries the rotate-90 transform utility when open
    expect(container.querySelector('.rotate-90')).toBeInTheDocument();
  });

  it('marks content aria-hidden when collapsed', async () => {
    const user = userEvent.setup();
    render(
      <PanelSection title="Section" id="sec">
        <p>content</p>
      </PanelSection>
    );

    const content = document.getElementById('sec-content');
    expect(content).toHaveAttribute('aria-hidden', 'false');

    await user.click(screen.getByRole('button'));
    expect(content).toHaveAttribute('aria-hidden', 'true');
  });
});
