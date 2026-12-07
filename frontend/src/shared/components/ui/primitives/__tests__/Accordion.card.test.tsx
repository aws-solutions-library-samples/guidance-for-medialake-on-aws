/**
 * Accordion card variant: separate option-group cards, several open at once,
 * summary in the trigger and its description, neutral outline on a problem.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Accordion, AccordionItem } from '../Accordion';

function renderCards(hasProblem = false) {
  return render(
    <Accordion variant="card" allowsMultipleExpanded defaultExpandedKeys={['required']}>
      <AccordionItem id="required" title="Required" trailing={<span>1 not set</span>}>
        Required body
      </AccordionItem>
      <AccordionItem
        id="vectors"
        title="Vectors"
        summary="Dimension 512 · Fused off"
        hasProblem={hasProblem}
      >
        Vectors body
      </AccordionItem>
    </Accordion>
  );
}

describe('Accordion card variant', () => {
  it('renders each group as a disclosure button with its summary as the description', () => {
    renderCards();
    const trigger = screen.getByRole('button', { name: /Vectors/ });
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    const describedBy = trigger.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy!)?.textContent).toBe('Dimension 512 · Fused off');
  });

  it('puts the trailing status words inside the trigger', () => {
    renderCards();
    const trigger = screen.getByRole('button', { name: /Required/ });
    expect(trigger.textContent).toContain('1 not set');
  });

  it('keeps Required open while a second group opens (several open at once)', async () => {
    const user = userEvent.setup();
    renderCards();
    await user.click(screen.getByRole('button', { name: /Vectors/ }));
    expect(screen.getByRole('button', { name: /Required/ }).getAttribute('aria-expanded')).toBe(
      'true'
    );
    expect(screen.getByRole('button', { name: /Vectors/ }).getAttribute('aria-expanded')).toBe(
      'true'
    );
  });

  it('toggles with Enter and Space', async () => {
    const user = userEvent.setup();
    renderCards();
    const trigger = screen.getByRole('button', { name: /Vectors/ });
    trigger.focus();
    await user.keyboard('{Enter}');
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    await user.keyboard(' ');
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
  });

  it('outlines an open group in the primary, and a group with a problem in the neutral tone', () => {
    const { unmount } = renderCards(false);
    const open = screen.getByRole('button', { name: /Required/ }).parentElement!;
    expect(open.className).toContain('border-[var(--field-group-outline)]');
    unmount();

    render(
      <Accordion variant="card" defaultExpandedKeys={['v']}>
        <AccordionItem id="v" title="Vectors" hasProblem>
          body
        </AccordionItem>
      </Accordion>
    );
    const problem = screen.getByRole('button', { name: /Vectors/ }).parentElement!;
    expect(problem.className).toContain('border-[var(--field-group-problem-outline)]');
  });
});
