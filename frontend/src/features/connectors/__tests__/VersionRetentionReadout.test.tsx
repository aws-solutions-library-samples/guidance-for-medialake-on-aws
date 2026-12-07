/**
 * VersionRetentionReadout — the retention in force, in words.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, cleanup, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

import { VersionRetentionReadout } from '../components/VersionRetentionReadout';

afterEach(cleanup);

describe('VersionRetentionReadout', () => {
  it('says the policy has not been evaluated when there is none', () => {
    render(<VersionRetentionReadout policy={undefined} />);
    expect(screen.getByTestId('version-retention-readout').textContent).toBe(
      'CONNECTORS.VERSIONS.NOT_EVALUATED'
    );
  });

  it('names the lifecycle rule a match_s3 count came from', () => {
    render(
      <VersionRetentionReadout
        policy={{
          mode: 'match_s3',
          maxVersions: 5,
          source: 's3_lifecycle',
          s3: { ruleId: 'keep-4', newerNoncurrentVersions: 4 },
        }}
      />
    );
    expect(screen.getByTestId('version-retention-reason').textContent).toBe(
      'CONNECTORS.VERSIONS.SOURCE_S3_LIFECYCLE:{"rule":"keep-4","newer":4}'
    );
  });

  it('makes a days-only lifecycle plain', () => {
    render(
      <VersionRetentionReadout
        policy={{
          mode: 'match_s3',
          maxVersions: 10,
          source: 's3_days_fallback',
          s3: { noncurrentDays: 30 },
        }}
      />
    );
    expect(screen.getByTestId('version-retention-reason').textContent).toBe(
      'CONNECTORS.VERSIONS.SOURCE_S3_DAYS:{"days":30}'
    );
  });

  it('says zero keeps everything, and always that S3 is never deleted from', () => {
    render(
      <VersionRetentionReadout policy={{ mode: 'fixed', maxVersions: 0, source: 'connector' }} />
    );
    expect(screen.getByTestId('version-retention-count').textContent).toBe(
      'CONNECTORS.VERSIONS.KEEP_ALL'
    );
    expect(screen.getByText('CONNECTORS.VERSIONS.NEVER_DELETES_S3')).toBeInTheDocument();
  });

  it('explains an unversioned bucket', () => {
    render(
      <VersionRetentionReadout
        policy={{ mode: 'match_s3', maxVersions: 1, source: 's3_unversioned' }}
      />
    );
    expect(screen.getByTestId('version-retention-reason').textContent).toBe(
      'CONNECTORS.VERSIONS.SOURCE_S3_UNVERSIONED'
    );
  });
});
