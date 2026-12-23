/**
 * The width badge on a canvas card.
 *
 * The canvas draws every card at its column's width, so the span a designer sets is
 * invisible until the preview. The badge states it, against the lane's own preset (the
 * same clamp the page applies), and follows the body when the inspector changes it.
 * The mocked `t` returns `key:values`, so the rows name keys and counts, not English.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { CompositionCanvas } from '../CompositionCanvas';
import { NO_FINDINGS } from '../../model/findings';

function body(columns: 'one' | 'two' | 'three', spans: Record<string, 1 | 2 | 3>) {
  return {
    schemaVersion: '1',
    entityTypeId: 'person',
    header: { titleBinding: 'name' },
    columns,
    sections: ['a', 'b', 'c'].map((id) => ({
      id,
      component: 'field-group',
      placement: spans[id] ? { span: spans[id] } : {},
    })),
  } as unknown as ViewDefinitionBody;
}

function canvas(definition: ViewDefinitionBody) {
  return (
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <CompositionCanvas
        body={definition}
        device="desktop"
        selection={{ kind: 'view' }}
        findings={NO_FINDINGS}
        confirmingDeleteFor={null}
        onSelect={vi.fn()}
        onMove={vi.fn()}
        onDuplicate={vi.fn()}
        onToggleVisible={vi.fn()}
        onArmDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
      />
    </QueryClientProvider>
  );
}

const badge = (id: string) => screen.getByTestId(`canvas-section-width-${id}`);

describe('canvas card width badge', () => {
  it('shows one, two and full width against a three-column lane', () => {
    render(canvas(body('three', { b: 2, c: 3 })));
    expect(
      within(badge('a')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS:1')
    ).toBeInTheDocument();
    expect(
      within(badge('b')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS:2')
    ).toBeInTheDocument();
    expect(within(badge('c')).getByText('VIEW_BUILDER.SECTION.WIDTH_FULL')).toBeInTheDocument();
  });

  it('clamps a span to the lane: span 3 in a two-column lane is full width', () => {
    render(canvas(body('two', { a: 3 })));
    expect(within(badge('a')).getByText('VIEW_BUILDER.SECTION.WIDTH_FULL')).toBeInTheDocument();
    expect(badge('a')).toHaveAttribute('data-span', '2');
  });

  it('calls every card in a one-column lane full width', () => {
    render(canvas(body('one', {})));
    expect(within(badge('b')).getByText('VIEW_BUILDER.SECTION.WIDTH_FULL')).toBeInTheDocument();
  });

  it('gives assistive technology a sentence, and hides the short text from it', () => {
    render(canvas(body('three', { b: 2 })));
    const spoken = within(badge('b')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS_SPOKEN:2');
    expect(spoken).toHaveClass('sr-only');
    expect(within(badge('b')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS:2')).toHaveAttribute(
      'aria-hidden',
      'true'
    );
  });

  it('updates when the span changes in the body', () => {
    const { rerender } = render(canvas(body('three', { a: 1 })));
    expect(
      within(badge('a')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS:1')
    ).toBeInTheDocument();
    rerender(canvas(body('three', { a: 2 })));
    expect(
      within(badge('a')).getByText('VIEW_BUILDER.SECTION.WIDTH_COLUMNS:2')
    ).toBeInTheDocument();
  });
});
