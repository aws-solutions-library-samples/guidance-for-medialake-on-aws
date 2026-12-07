/**
 * EnvironmentChip — Unit Tests
 *
 * Validates: env swatch + alias name + served version rendering, the
 * "N behind" nudge state, accessibility labelling, and the press affordance
 * that opens the promote flow.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { EnvironmentChip, EnvironmentChipRow } from '../components/EnvironmentChip';
import type { EnvironmentAlias } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const upToDate: EnvironmentAlias = {
  alias: 'production',
  version: 3,
  environment: 'production',
  versionsBehind: 0,
};

const behind: EnvironmentAlias = {
  alias: 'production',
  version: 1,
  environment: 'production',
  versionsBehind: 2,
};

describe('EnvironmentChip', () => {
  it('renders alias name and served version', () => {
    render(<EnvironmentChip alias={upToDate} />);
    expect(screen.getByText('production')).toBeInTheDocument();
    expect(
      screen.getByText('PIPELINES.ENVIRONMENT_CHIP.VERSION:{"version":3}')
    ).toBeInTheDocument();
  });

  it('shows the "N behind" nudge only when trailing', () => {
    const { rerender } = render(<EnvironmentChip alias={upToDate} />);
    expect(screen.queryByText(/BEHIND:/)).not.toBeInTheDocument();

    rerender(<EnvironmentChip alias={behind} />);
    expect(screen.getByText('PIPELINES.ENVIRONMENT_CHIP.BEHIND:{"count":2}')).toBeInTheDocument();
  });

  it('is a status element with an accessible label when not pressable', () => {
    render(<EnvironmentChip alias={upToDate} />);
    const status = screen.getByRole('status');
    expect(status).toHaveAccessibleName(
      'PIPELINES.ENVIRONMENT_CHIP.ARIA_LABEL:{"environment":"production","alias":"production","version":3}'
    );
  });

  it('becomes a button and fires onPress when pressable', () => {
    const onPress = vi.fn();
    render(<EnvironmentChip alias={behind} onPress={onPress} />);
    const button = screen.getByRole('button');
    fireEvent.click(button);
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe('EnvironmentChipRow', () => {
  it('renders one chip per alias', () => {
    const aliases: EnvironmentAlias[] = [
      { alias: 'staging', version: 3, environment: 'staging', versionsBehind: 0 },
      { alias: 'production', version: 1, environment: 'production', versionsBehind: 2 },
    ];
    render(<EnvironmentChipRow aliases={aliases} />);
    expect(screen.getByText('staging')).toBeInTheDocument();
    expect(screen.getByText('production')).toBeInTheDocument();
  });

  it('renders nothing for empty aliases', () => {
    const { container } = render(<EnvironmentChipRow aliases={[]} />);
    expect(container.firstChild).toBeNull();
  });
});
