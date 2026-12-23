/**
 * `facts-strip`: one compact, read-only row of up to six key facts.
 *
 * The component reads no query (it draws from the entity the page already holds), so it is
 * rendered directly with only i18n stubbed. The four states a section has — bound, empty,
 * not bound and loading — are each pinned, plus the three rules that make it a strip rather
 * than a second metadata card: no value means no fact, six at most, and no editing.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { FactsStripSection } from '../metadata/FactsStripSection';
import { SectionVisibilityProvider, useHiddenSectionIds } from '../SectionVisibilityContext';
import { MAX_FACTS, factsOf } from '../metadata/metadataSectionModel';
import { sectionSkeletonSpec } from '../sectionSkeletons';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

const strip = (bindings?: Record<string, unknown>): ViewSectionDefinition => ({
  id: 'facts',
  component: 'facts-strip',
  label: 'Facts',
  ...(bindings ? { bindings } : {}),
});

const entityWith = (metadata: Record<string, unknown>): Entity =>
  ({
    entityId: 'ent-1',
    entityTypeId: 'organization',
    name: 'Example Org',
    metadata,
  }) as unknown as Entity;

const show = (section: ViewSectionDefinition, entity?: Entity) =>
  render(<FactsStripSection section={section} entityId="ent-1" entity={entity} />);

describe('facts-strip, bound', () => {
  it('draws each fact as a label over a value, in authored order', () => {
    show(
      strip({ namespace: 'org.profile', fields: ['founded', 'headquarters', 'type'] }),
      entityWith({
        'org.profile': { type: 'Broadcaster', founded: 1998, headquarters: 'Example City' },
      })
    );
    const list = screen.getByTestId('facts-strip-facts');
    expect(list.tagName).toBe('DL');
    expect(list).toHaveAttribute('data-fact-count', '3');
    const labels = [...list.querySelectorAll('dt')].map((node) => node.textContent);
    expect(labels).toEqual(['founded', 'headquarters', 'type']);
    const values = [...list.querySelectorAll('dd')].map((node) => node.textContent);
    expect(values).toEqual(['1998', 'Example City', 'Broadcaster']);
  });

  it('reads loose entity fields when no namespace is bound, like a field group', () => {
    show(strip({ fields: ['born'] }), entityWith({ born: '1970' }));
    expect(screen.getByTestId('facts-strip-fact-facts-born')).toHaveTextContent('1970');
  });

  it('does not draw a fact that has no value, and keeps the next one that has', () => {
    show(
      strip({ namespace: 'org.profile', fields: ['founded', 'headquarters', 'type'] }),
      entityWith({ 'org.profile': { founded: null, headquarters: '', type: 'Broadcaster' } })
    );
    // An unset field (`null`) is not a fact, and neither is an empty string: the strip
    // draws only what has something to say.
    expect(screen.queryByTestId('facts-strip-fact-facts-founded')).not.toBeInTheDocument();
    expect(screen.getByTestId('facts-strip-fact-facts-type')).toBeInTheDocument();
  });

  it('draws at most six facts, the first six that have a value', () => {
    const fields = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
    const metadata = Object.fromEntries(fields.map((field) => [field, `v-${field}`]));
    metadata.a = null as unknown as string;
    show(strip({ namespace: 'ns', fields }), entityWith({ ns: metadata }));
    expect(MAX_FACTS).toBe(6);
    const list = screen.getByTestId('facts-strip-facts');
    expect(list).toHaveAttribute('data-fact-count', '6');
    expect(screen.queryByTestId('facts-strip-fact-facts-a')).not.toBeInTheDocument();
    expect(screen.getByTestId('facts-strip-fact-facts-g')).toBeInTheDocument();
    expect(screen.queryByTestId('facts-strip-fact-facts-h')).not.toBeInTheDocument();
  });

  it('is read-only: no button, no input, no edit affordance', () => {
    show(
      strip({ namespace: 'org.profile', fields: ['founded'] }),
      entityWith({ 'org.profile': { founded: 1998 } })
    );
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });
});

describe('facts-strip, the other three states', () => {
  it('is the designed empty state when no bound field has a value', () => {
    show(
      strip({ namespace: 'org.profile', fields: ['founded'] }),
      entityWith({ 'org.profile': {} })
    );
    expect(screen.getByTestId('facts-strip-empty-facts')).toBeInTheDocument();
    expect(screen.queryByTestId('facts-strip-facts')).not.toBeInTheDocument();
  });

  it('is the not-bound state when no fields are authored', () => {
    show(strip({ namespace: 'org.profile' }), entityWith({ 'org.profile': { founded: 1998 } }));
    expect(screen.getByTestId('facts-strip-unbound-facts')).toBeInTheDocument();
    expect(screen.queryByTestId('facts-strip-empty-facts')).not.toBeInTheDocument();
    show(strip());
    expect(screen.getAllByTestId('facts-strip-unbound-facts')).toHaveLength(2);
  });

  it('is a skeleton, never the empty state, before the entity has landed', () => {
    show(strip({ fields: ['born'] }), undefined);
    expect(screen.getByTestId('facts-strip-pending-facts')).toBeInTheDocument();
    expect(screen.queryByTestId('facts-strip-empty-facts')).not.toBeInTheDocument();
  });

  it('reserves a static one-row height for the lazy placeholder', () => {
    const spec = sectionSkeletonSpec(strip({ fields: ['born'] }));
    expect(spec.mode).toBe('static');
    expect(spec.height).toBeGreaterThan(0);
  });
});

describe('facts-strip and hideWhenEmpty', () => {
  function HiddenIds() {
    return <output data-testid="hidden-ids">{[...useHiddenSectionIds()].join(',')}</output>;
  }
  const showOnPage = (section: ViewSectionDefinition, entity?: Entity) =>
    render(
      <SectionVisibilityProvider>
        <FactsStripSection section={section} entityId="ent-1" entity={entity} />
        <HiddenIds />
      </SectionVisibilityProvider>
    );
  const bound = { namespace: 'org.profile', fields: ['founded'] };

  it('reports itself empty when no bound fact has a value, so the page can drop it', () => {
    showOnPage({ ...strip(bound), hideWhenEmpty: true }, entityWith({ 'org.profile': {} }));
    expect(screen.getByTestId('hidden-ids')).toHaveTextContent('facts');
  });

  it('stays on the page by default, with a value, while loading and when not bound', () => {
    showOnPage(strip(bound), entityWith({ 'org.profile': {} }));
    showOnPage(
      { ...strip(bound), hideWhenEmpty: true },
      entityWith({ 'org.profile': { founded: 1998 } })
    );
    showOnPage({ ...strip(bound), hideWhenEmpty: true }, undefined);
    showOnPage({ ...strip(), hideWhenEmpty: true }, entityWith({}));
    for (const node of screen.getAllByTestId('hidden-ids')) expect(node).toBeEmptyDOMElement();
  });
});

describe('factsOf', () => {
  it('is null (the authoring gap) rather than empty when no fields are bound', () => {
    expect(factsOf(strip({ namespace: 'x' }), entityWith({}), () => 'v')).toBeNull();
  });

  it('applies the formatter, and a null from it drops the fact', () => {
    const facts = factsOf(strip({ fields: ['a', 'b'] }), entityWith({ a: 1, b: 2 }), (value) =>
      value === 1 ? null : `n${String(value)}`
    );
    expect(facts).toEqual([{ field: 'b', text: 'n2' }]);
  });
});
