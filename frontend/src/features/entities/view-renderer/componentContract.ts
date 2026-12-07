/**
 * The contract every registered section component satisfies.
 *
 * Its own module so that both `registry.tsx` and the section components can
 * depend on it without a cycle.
 */

import type { ComponentType } from 'react';
import type { ContextSummary } from '../api';
import type { Entity } from '../types';
import type { ViewSectionDefinition } from './types';

/**
 * What every registered section component receives.
 *
 * `entity` and `summary` are OPTIONAL because a section renders as soon as the
 * definition resolves — the two page-open reads it draws context from run in
 * PARALLEL with resolution, not before it, so a section must be able to
 * render before they land.
 */
export interface ViewComponentProps {
  section: ViewSectionDefinition;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
}

/** A registered section component. */
export type ViewComponent = ComponentType<ViewComponentProps>;
