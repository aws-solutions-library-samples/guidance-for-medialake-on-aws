/**
 * The step settings marker on the canvas card.
 */

import { describe, expect, it } from 'vitest';
import { render, screen } from '@/test/utils';
import type { NodeData } from '../types';
import { StepSettingsMarker } from '../components/StepSettingsMarker';

const base = { fieldValues: { model: 'm' } } as unknown as NodeData;

describe('StepSettingsMarker', () => {
  it('is absent while every setting is at its default', () => {
    const { container } = render(<StepSettingsMarker data={base} />);
    expect(container.querySelector('[data-step-settings-marker]')).toBeNull();
  });

  it('names what changed and shows the note in its tooltip', () => {
    render(
      <StepSettingsMarker
        data={
          {
            ...base,
            fieldValues: { model: 'm', on_failure: 'continue' },
            retryPolicy: { maxAttempts: 5 },
            compute: { type: 'lambda', timeoutSeconds: 300 },
            note: 'Owned by search.',
          } as unknown as NodeData
        }
      />
    );
    const marker = screen.getByRole('img', { name: /^Step settings changed:/ });
    expect(marker.getAttribute('aria-label')).toBe(
      'Step settings changed: Timeout 300 seconds, Retries 5, If this step fails Run its failure output, then continue'
    );
    expect(marker.getAttribute('title')).toContain('Note: Owned by search.');
  });

  it('shows for a note alone', () => {
    render(<StepSettingsMarker data={{ ...base, note: 'Read me' } as unknown as NodeData} />);
    expect(screen.getByRole('img', { name: 'This step has a note' })).toBeInTheDocument();
  });
});
