/**
 * updateAvailabilityGate — the Q4 rule.
 *
 * Pins exactly when node-update chips show for a pipeline, so the list and the
 * canvas cannot diverge on it.
 */
import { describe, expect, it } from 'vitest';

import { shouldShowNodeUpdates, shouldShowTemplateChip } from '../updateAvailabilityGate';

describe('shouldShowNodeUpdates', () => {
  it('shows node updates for a hand-built pipeline (no source template)', () => {
    expect(shouldShowNodeUpdates(null, undefined)).toBe(true);
    expect(shouldShowNodeUpdates(undefined, 'no_lineage')).toBe(true);
  });

  it('suppresses node updates when template-derived and current', () => {
    expect(shouldShowNodeUpdates('tmpl-1', 'current')).toBe(false);
  });

  it('suppresses node updates when a template update is the live remedy', () => {
    expect(shouldShowNodeUpdates('tmpl-1', 'update_available')).toBe(false);
  });

  it('shows node updates when the source template is gone', () => {
    expect(shouldShowNodeUpdates('tmpl-1', 'source_unavailable')).toBe(true);
  });

  it('shows node updates when the template state is unknown', () => {
    expect(shouldShowNodeUpdates('tmpl-1', undefined)).toBe(true);
  });
});

describe('shouldShowTemplateChip', () => {
  it('shows only for update_available', () => {
    expect(shouldShowTemplateChip('update_available')).toBe(true);
    expect(shouldShowTemplateChip('current')).toBe(false);
    expect(shouldShowTemplateChip('source_unavailable')).toBe(false);
    expect(shouldShowTemplateChip(undefined)).toBe(false);
  });
});
