/**
 * `entity-graph` — the inline neighbourhood section.
 *
 * Two things worth pinning, because both are the reason this key exists rather than
 * being served by what was already registered:
 *
 * - it resolves through THE registry (so the registry conformance gate and the runtime
 *   agree), and it is a DIFFERENT component from `graph-launcher` — the launcher is a
 *   button that opens a modal, this renders the surface on the page;
 * - it needs no configuration: an unconfigured section renders the panel, because
 *   depth and the table/graph mode are reader state.
 *
 * The panel itself is covered by its own tests (`EntityGraphPanel`); this asserts the
 * wiring, which is what registering a 13th component actually changed.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { COMPONENT_REGISTRY, resolveComponent } from '../registry';
import { EntityGraphSection } from '../graph/EntityGraphSection';
import { GraphLauncherSection } from '../support/GraphLauncherSection';
import type { ViewSectionDefinition } from '../types';

vi.mock('../../components/EntityGraphPanel', () => ({
  EntityGraphPanel: ({ entityId }: { entityId: string }) => (
    <div data-testid="entity-graph-panel" data-entity-id={entityId} />
  ),
}));

const section: ViewSectionDefinition = {
  id: 'entities',
  component: 'entity-graph',
  label: 'Entities',
};

describe('the entity-graph section', () => {
  it('is registered, and is not the graph launcher', () => {
    expect(resolveComponent('entity-graph')).toBe(EntityGraphSection);
    expect(COMPONENT_REGISTRY['entity-graph']).toBe(EntityGraphSection);
    expect(COMPONENT_REGISTRY['entity-graph']).not.toBe(GraphLauncherSection);
  });

  it('renders the inline neighbourhood panel for the page entity', () => {
    render(<EntityGraphSection section={section} entityId="ent-1" />);

    const panel = screen.getByTestId('entity-graph-panel');
    expect(panel).toBeInTheDocument();
    expect(panel).toHaveAttribute('data-entity-id', 'ent-1');
  });
});
