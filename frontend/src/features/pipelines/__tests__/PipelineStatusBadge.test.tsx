/**
 * PipelineStatusBadge — Unit Tests
 *
 * Tests that PipelineStatusBadge renders the correct badge variant
 * and translated status text for each pipeline status.
 *
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { PipelineStatusBadge } from '../components/PipelineStatusBadge';
import type { PipelineStatus } from '../types';

// Mock i18n — return the key as the value
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Mock hooks/useI18n as well since the component may resolve through either path
vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

describe('PipelineStatusBadge', () => {
  it('renders translated text for deployed status', () => {
    render(<PipelineStatusBadge status="deployed" />);
    expect(screen.getByText('PIPELINES.STATUS.DEPLOYED')).toBeInTheDocument();
  });

  it('renders translated text for failed status', () => {
    render(<PipelineStatusBadge status="failed" />);
    expect(screen.getByText('PIPELINES.STATUS.FAILED')).toBeInTheDocument();
  });

  it('renders translated text for draft status', () => {
    render(<PipelineStatusBadge status="draft" />);
    expect(screen.getByText('PIPELINES.STATUS.DRAFT')).toBeInTheDocument();
  });

  it('renders translated text for paused status', () => {
    render(<PipelineStatusBadge status="paused" />);
    expect(screen.getByText('PIPELINES.STATUS.PAUSED')).toBeInTheDocument();
  });

  it('renders translated text for initializing status', () => {
    render(<PipelineStatusBadge status="initializing" />);
    expect(screen.getByText('PIPELINES.STATUS.INITIALIZING')).toBeInTheDocument();
  });

  it.each<{ status: PipelineStatus; expectedClass: string }>([
    { status: 'deployed', expectedClass: 'bg-status-success-bg' },
    { status: 'failed', expectedClass: 'bg-status-error-bg' },
    { status: 'draft', expectedClass: 'bg-[var(--surface-bg)]' },
    { status: 'initializing', expectedClass: 'bg-status-warning-bg' },
    { status: 'deleting', expectedClass: 'bg-status-error-bg' },
    { status: 'paused', expectedClass: 'bg-[var(--surface-bg)]' },
  ])('uses correct badge variant class for $status', ({ status, expectedClass }) => {
    const { container } = render(<PipelineStatusBadge status={status} />);
    const badge = container.querySelector('span');
    expect(badge?.className).toContain(expectedClass);
  });
});
