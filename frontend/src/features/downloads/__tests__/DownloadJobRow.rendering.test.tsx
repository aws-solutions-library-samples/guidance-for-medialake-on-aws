import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key} ${JSON.stringify(opts)}` : key,
    i18n: { language: 'en' },
  }),
}));

import { DownloadJobRow } from '../components/DownloadJobRow';
import type { DownloadJob } from '../types';

const job: DownloadJob = {
  jobId: 'j1',
  name: 'Interview clips',
  kind: 'zip',
  state: 'rendering',
  isActive: true,
  fileCount: 5,
  totalBytes: 1000,
  renderTotal: 5,
  renderDone: 2,
  renderFailed: 1,
  createdAt: '2026-11-04T00:00:00Z',
};

describe('DownloadJobRow while rendering', () => {
  it('says how many clips have rendered', () => {
    render(
      <ul>
        <DownloadJobRow job={job} onDownload={vi.fn()} onRemove={vi.fn()} canRestore={false} />
      </ul>
    );
    expect(screen.getByText(/DOWNLOADS\.RENDERING_PROGRESS/).textContent).toContain(
      '{"done":3,"total":5}'
    );
    expect(screen.getByLabelText('DOWNLOADS.CANCEL')).toBeTruthy();
  });
});
