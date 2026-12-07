/**
 * The two "no real component" section states.
 *
 * Both share one frame on purpose: a definition naming an unknown component must
 * read as an honest gap of the same weight as a not-yet-built one, never as a
 * crash and never as blank space.
 *
 * - {@link SectionStub} — what all 12 registry keys currently point at. Stories
 *   1.10–1.15 replace them one at a time.
 * - {@link MissingComponentSection} — the designed degraded state for a
 *   `component` value this build has no registry entry for.
 *
 * Kept out of `registry.tsx` so that file exports only the registry map and its
 * helpers (mixing component and non-component exports in one module breaks Fast
 * Refresh — the repo lints for it).
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { ViewComponentProps } from './componentContract';

/**
 * Shared placeholder frame.
 *
 * Micro-size text binds `text-ev-micro-muted`, never `text-text-tertiary`, which
 * fails AA below `text-xs` in 16 of 28 theme × mode combos.
 */
function SectionPlaceholder({
  title,
  description,
  tone,
}: {
  title: string;
  description: string;
  tone: 'pending' | 'unavailable';
}) {
  return (
    <div
      className={clsx(
        'rounded-lg border border-dashed border-[var(--surface-border)] p-4',
        tone === 'unavailable' ? 'bg-status-warning-bg' : 'bg-[var(--surface-bg)]'
      )}
      data-testid={tone === 'unavailable' ? 'section-unavailable' : 'section-stub'}
    >
      <p
        className={clsx(
          'text-xs font-medium',
          tone === 'unavailable' ? 'text-status-warning-text' : 'text-text-secondary'
        )}
      >
        {title}
      </p>
      <p className="mt-1 text-micro-1 text-ev-micro-muted">{description}</p>
    </div>
  );
}

/**
 * The placeholder every registered key currently points at. Names the component
 * key, so a configured page shows WHICH section is coming rather than a blank
 * rectangle.
 */
export function SectionStub({ section }: ViewComponentProps) {
  const { t } = useI18n('entities');
  return (
    <SectionPlaceholder
      tone="pending"
      title={t('VIEW_RENDERER.SECTION_NOT_BUILT')}
      description={t('VIEW_RENDERER.SECTION_NOT_BUILT_DESC', { component: section.component })}
    />
  );
}

/**
 * The definition names a component this build has no registry entry for (a
 * newer platform definition against an older bundle). Renders in place of the
 * section — never blank, and never a thrown error that would take the page down.
 */
export function MissingComponentSection({ section }: ViewComponentProps) {
  const { t } = useI18n('entities');
  return (
    <SectionPlaceholder
      tone="unavailable"
      title={t('VIEW_RENDERER.SECTION_UNAVAILABLE')}
      description={t('VIEW_RENDERER.SECTION_UNAVAILABLE_DESC', { component: section.component })}
    />
  );
}
