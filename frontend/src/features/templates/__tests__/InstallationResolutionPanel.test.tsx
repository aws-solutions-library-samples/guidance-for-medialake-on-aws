/**
 * The preview's shared-resource report: adopt / upgrade / blocked, with remedies.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/config/surface', () => ({ surfaceClasses: () => 'surface' }));

import { InstallationResolutionPanel } from '../components/InstallationResolutionPanel';
import type { InstallationPlanSummary, ResourceResolution } from '../types';

function row(over: Partial<ResourceResolution> = {}): ResourceResolution {
  return {
    logicalId: 'schema.interview',
    kind: 'schema',
    resourceRef: 'interview-entity-type',
    resourceKey: 'schema:interview-entity-type',
    action: 'adopt',
    fromVersion: '1.0.0',
    toVersion: '1.0.0',
    impacts: [
      {
        installation: 'package:news-persona-package',
        logicalId: 'schema.other',
        declaredRange: '^1.0.0',
        pinnedVersion: '1.0.0',
        compatibility: 'pinned',
      },
    ],
    blocker: null,
    lastConsumer: false,
    heldBackBy: [],
    ...over,
  };
}

function summary(rows: ResourceResolution[], executable = true): InstallationPlanSummary {
  return {
    installation: 'package:news-interview-extraction-suite',
    intent: 'install',
    executable,
    resolution: { resources: rows },
    blockers: rows.filter((r) => r.action === 'blocked'),
    installedVersion: null,
  };
}

describe('the shared-resource report', () => {
  it('renders nothing when the install only creates', () => {
    const { container } = render(
      <InstallationResolutionPanel summary={summary([row({ action: 'create', impacts: [] })])} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('names each resource that is shared and who else uses it', () => {
    render(<InstallationResolutionPanel summary={summary([row()])} />);
    expect(screen.getByText('interview-entity-type')).toBeInTheDocument();
    expect(screen.getByText(/INSTALLATION\.ALSO_USED_PINNED/)).toHaveTextContent(
      'package:news-persona-package'
    );
  });

  it('says when an install republishes a resource an uninstall retired', () => {
    render(
      <InstallationResolutionPanel
        summary={summary([row({ action: 'upgrade', impacts: [], revive: true })])}
      />
    );
    expect(screen.getByText('INSTALLATION.REVIVE')).toBeInTheDocument();
  });

  it('says nothing about republishing for an ordinary upgrade', () => {
    render(<InstallationResolutionPanel summary={summary([row({ action: 'upgrade' })])} />);
    expect(screen.queryByText('INSTALLATION.REVIVE')).not.toBeInTheDocument();
  });

  it('shows an upgrade as from → to', () => {
    render(
      <InstallationResolutionPanel
        summary={summary([row({ action: 'upgrade', fromVersion: '1.0.0', toVersion: '1.2.0' })])}
      />
    );
    expect(screen.getByText('1.0.0 → 1.2.0')).toBeInTheDocument();
  });

  it('announces a blocker with the release that clears it', () => {
    render(
      <InstallationResolutionPanel
        summary={summary(
          [
            row({
              action: 'blocked',
              blocker: {
                reason: 'incompatible_consumer',
                message: 'needs interview-entity-type 2.0.0',
                blocking: ['package:news-persona-package'],
                remedies: [{ installation: 'package:news-persona-package', upgradeTo: '1.3.0' }],
              },
            }),
          ],
          false
        )}
      />
    );
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('needs interview-entity-type 2.0.0')).toBeInTheDocument();
    expect(screen.getByText(/INSTALLATION\.REMEDY_UPGRADE/)).toHaveTextContent('1.3.0');
  });

  it('says plainly when no release would clear a blocker', () => {
    render(
      <InstallationResolutionPanel
        summary={summary(
          [
            row({
              action: 'blocked',
              blocker: {
                reason: 'incompatible_consumer',
                message: 'blocked',
                blocking: ['package:a'],
                remedies: [{ installation: 'package:a', upgradeTo: null }],
              },
            }),
          ],
          false
        )}
      />
    );
    expect(screen.getByText(/INSTALLATION\.REMEDY_NONE/)).toBeInTheDocument();
  });
});
