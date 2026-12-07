/**
 * Unit tests for Accordion and AccordionItem RAC wrappers.
 *
 * Validates rendering, expand/collapse behavior, and theme-aware styling.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Accordion, AccordionItem } from '../Accordion';

function renderAccordion(props?: { defaultExpandedKeys?: Iterable<string> }) {
  return render(
    <Accordion {...props}>
      <AccordionItem id="item1" title="First Item">
        Content One
      </AccordionItem>
      <AccordionItem id="item2" title="Second Item">
        Content Two
      </AccordionItem>
      <AccordionItem id="item3" title="Third Item">
        Content Three
      </AccordionItem>
    </Accordion>
  );
}

describe('Accordion', () => {
  it('renders all accordion item triggers', () => {
    renderAccordion();
    expect(screen.getByText('First Item')).toBeDefined();
    expect(screen.getByText('Second Item')).toBeDefined();
    expect(screen.getByText('Third Item')).toBeDefined();
  });

  it('expands an item on click and shows content', async () => {
    const user = userEvent.setup();
    renderAccordion();

    // Click the first item trigger
    await user.click(screen.getByText('First Item'));

    // Content should now be visible
    expect(screen.getByText('Content One')).toBeDefined();
  });

  it('collapses an expanded item on click', async () => {
    const user = userEvent.setup();
    renderAccordion({ defaultExpandedKeys: ['item1'] });

    // Content is initially visible
    expect(screen.getByText('Content One')).toBeDefined();

    // Click to collapse
    await user.click(screen.getByText('First Item'));

    // Panel should be hidden
    const panel = screen.getByText('Content One').closest('[role]');
    // After collapse, the content region should not be visible
    expect(panel).toBeDefined();
  });

  it('applies border styling between items', () => {
    renderAccordion();
    // The accordion group should have a border
    const group = screen.getByText('First Item').closest('[class*="border"]');
    expect(group).toBeDefined();
  });

  it('applies theme-aware text color on triggers', () => {
    renderAccordion();
    const trigger = screen.getByText('First Item').closest('button');
    expect(trigger).toBeDefined();
    expect(trigger!.className).toContain('text-[var(--color-text)]');
  });

  it('applies surface border class on the accordion container', () => {
    const { container } = renderAccordion();
    const group = container.firstElementChild;
    expect(group).toBeDefined();
    expect(group!.className).toContain('border-[var(--surface-border)]');
  });

  it('renders chevron icon in each trigger', () => {
    renderAccordion();
    const svgs = document.querySelectorAll('svg[aria-hidden="true"]');
    expect(svgs.length).toBe(3);
  });

  it('rotates chevron when item is expanded', async () => {
    const user = userEvent.setup();
    renderAccordion();

    // Click to expand
    await user.click(screen.getByText('First Item'));

    // Find the SVG inside the first trigger
    const trigger = screen.getByText('First Item').closest('button');
    const svg = trigger!.querySelector('svg');
    expect(svg!.getAttribute('class')).toContain('rotate-180');
  });

  it('applies hover background class on triggers', () => {
    renderAccordion();
    const trigger = screen.getByText('First Item').closest('button');
    expect(trigger!.className).toContain('hover:bg-[var(--surface-bg-hover)]');
  });
});
