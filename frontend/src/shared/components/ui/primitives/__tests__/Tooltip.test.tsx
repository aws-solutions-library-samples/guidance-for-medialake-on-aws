/**
 * Unit tests for Tooltip RAC wrapper.
 *
 * Validates trigger rendering, tooltip content display on hover,
 * surface class application, and placement prop support.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Button } from '../Button';
import { Tooltip } from '../Tooltip';

describe('Tooltip', () => {
  it('renders trigger children', () => {
    render(
      <Tooltip content="Help text">
        <Button>Hover me</Button>
      </Tooltip>
    );
    expect(screen.getByRole('button', { name: 'Hover me' })).toBeDefined();
  });

  it('shows tooltip content on focus (keyboard trigger)', async () => {
    const user = userEvent.setup();
    render(
      <Tooltip content="Help text" delay={0}>
        <Button>Hover me</Button>
      </Tooltip>
    );

    // Focus via keyboard — RAC tooltips show on focus as well as hover
    await user.tab();
    expect(await screen.findByRole('tooltip')).toBeDefined();
    expect(screen.getByRole('tooltip').textContent).toBe('Help text');
  });

  it('applies tooltip surface classes', async () => {
    const user = userEvent.setup();
    render(
      <Tooltip content="Styled tip" delay={0}>
        <Button>Trigger</Button>
      </Tooltip>
    );

    await user.tab();
    const tooltip = await screen.findByRole('tooltip');
    // surfaceClasses('tooltip') includes px-3, py-2, text-sm
    expect(tooltip.className).toContain('px-3');
    expect(tooltip.className).toContain('py-2');
    expect(tooltip.className).toContain('text-sm');
    // A tooltip floats over content the surface cannot know about, so it takes
    // the OPAQUE overlay tier rather than a glass one — otherwise the text
    // behind it (a list row, a workflow node) reads through its own text.
    expect(tooltip.className).toContain('bg-surface-overlay');
    // The named floating layer, not a hand-picked number.
    expect(tooltip.className).toContain('z-floating');
    expect(tooltip.className).toContain('rounded-lg');
  });

  it('supports placement prop', async () => {
    const user = userEvent.setup();
    const { container } = render(
      <Tooltip content="Bottom tip" placement="bottom" delay={0}>
        <Button>Trigger</Button>
      </Tooltip>
    );

    await user.tab();
    const tooltip = await screen.findByRole('tooltip');
    // RAC sets data-placement attribute on the tooltip element
    const placementEl =
      tooltip.getAttribute('data-placement') ??
      container.querySelector('[data-placement]')?.getAttribute('data-placement');
    expect(placementEl).toBe('bottom');
  });
});
