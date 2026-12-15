import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { LicenseLabel } from '../components/LicenseLabel';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const flux = {
  name: 'FLUX Non-Commercial License',
  url: 'https://huggingface.co/black-forest-labs/FLUX.2-dev/blob/main/LICENSE.md',
  commercialUse: 'non-commercial' as const,
};

describe('LicenseLabel', () => {
  it('links the licence text and flags a non-commercial licence', () => {
    render(<LicenseLabel license="LicenseRef-FLUX-Non-Commercial" info={flux} />);
    expect(screen.getByRole('link', { name: flux.name })).toHaveAttribute('href', flux.url);
    expect(screen.getByText('AI_MODELS.SELF_HOSTED.NON_COMMERCIAL')).toBeInTheDocument();
  });

  it('flags a restricted licence differently', () => {
    render(
      <LicenseLabel
        license="LicenseRef-LTX-2-Community"
        info={{ ...flux, name: 'LTX-2', commercialUse: 'restricted', note: 'USD 10M' }}
      />
    );
    expect(screen.getByText('AI_MODELS.SELF_HOSTED.COMMERCIAL_RESTRICTED')).toBeInTheDocument();
  });

  it('shows no badge for an open licence and falls back to the id without info', () => {
    const { rerender } = render(
      <LicenseLabel
        license="MIT"
        info={{ ...flux, name: 'MIT License', commercialUse: 'allowed' }}
      />
    );
    expect(screen.queryByText(/NON_COMMERCIAL|RESTRICTED/)).toBeNull();
    rerender(<LicenseLabel license="MIT" />);
    expect(screen.getByText('MIT')).toBeInTheDocument();
  });
});
