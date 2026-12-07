/**
 * ModelStatusBadge — a model the integration cannot invoke is not shown as Active,
 * and neither is one the provider account is not entitled to.
 *
 * "Not supported yet" (Media Lake cannot call it) and "Access required" (the
 * provider account must request access, then sync) name different fixes, so the
 * badge must never show one where the other applies.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ModelStatusBadge } from '../components/ModelStatusBadge';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

describe('ModelStatusBadge', () => {
  it('shows the lifecycle status for an invocable model', () => {
    render(<ModelStatusBadge status="active" />);
    expect(screen.getByText('AI_MODELS.STATUS.ACTIVE')).toBeInTheDocument();
  });

  it('shows "Not supported yet" with the reason instead of Active', () => {
    render(<ModelStatusBadge status="active" unsupportedReason="voice changer is not supported" />);
    expect(screen.queryByText('AI_MODELS.STATUS.ACTIVE')).toBeNull();
    const badge = screen.getByText('AI_MODELS.STATUS.NOT_SUPPORTED');
    expect(badge.closest('[title]')).toHaveAttribute('title', 'voice changer is not supported');
    expect(
      screen.getByLabelText('AI_MODELS.STATUS.NOT_SUPPORTED: voice changer is not supported')
    ).toBeInTheDocument();
  });

  it('shows "Access required" with the fix as help text when the account is not entitled', () => {
    render(<ModelStatusBadge status="active" access="request_access" />);
    expect(screen.queryByText('AI_MODELS.STATUS.ACTIVE')).toBeNull();
    expect(screen.queryByText('AI_MODELS.STATUS.NOT_SUPPORTED')).toBeNull();
    const badge = screen.getByText('AI_MODELS.STATUS.ACCESS_REQUIRED');
    expect(badge.closest('[title]')).toHaveAttribute(
      'title',
      'AI_MODELS.STATUS.ACCESS_REQUIRED_HELP'
    );
    expect(
      screen.getByLabelText(
        'AI_MODELS.STATUS.ACCESS_REQUIRED: AI_MODELS.STATUS.ACCESS_REQUIRED_HELP'
      )
    ).toBeInTheDocument();
  });

  it('keeps "Not supported yet" when a model is both unsupported and access-gated', () => {
    // Requesting access would not make it callable, so the badge must not suggest it.
    render(
      <ModelStatusBadge
        status="active"
        unsupportedReason="contract unknown"
        access="request_access"
      />
    );
    expect(screen.getByText('AI_MODELS.STATUS.NOT_SUPPORTED')).toBeInTheDocument();
    expect(screen.queryByText('AI_MODELS.STATUS.ACCESS_REQUIRED')).toBeNull();
  });

  it('shows the lifecycle status for an entitled model', () => {
    render(<ModelStatusBadge status="deprecated" access="enabled" />);
    expect(screen.getByText('AI_MODELS.STATUS.DEPRECATED')).toBeInTheDocument();
    expect(screen.queryByText('AI_MODELS.STATUS.ACCESS_REQUIRED')).toBeNull();
  });
});
