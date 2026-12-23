/**
 * The per-resource rows, and specifically what a failed row *says*.
 *
 * Before the error-code catalog this sub-row rendered `TEMPLATE-024 · create returned
 * 409 without a resource id` — an internal identifier and a description of the
 * mechanism, neither of which tells a user what to do. These tests assert the row now
 * leads with the explanation and still carries both of the old parts, because dropping
 * the code would take away the only handle support has.
 *
 * `t` resolves against the real EN locale file rather than a stub map, so the copy
 * itself is under test: a catalog entry wired to a key that does not exist would
 * otherwise pass with the key echoed back.
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const EN: Record<string, unknown> = JSON.parse(
  readFileSync(join(here, '..', '..', '..', 'i18n', 'locales', 'en', 'templates.json'), 'utf8')
);

/** Resolve `templates:a.b.c` against the real locale document. */
function translate(key: string, options?: Record<string, unknown>): string {
  const path = key.replace(/^templates:/, '').split('.');
  let node: unknown = EN;
  for (const segment of path) {
    if (typeof node !== 'object' || node === null) return key;
    node = (node as Record<string, unknown>)[segment];
  }
  if (typeof node !== 'string') return key;
  return node.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
}

const i18nStub = {
  t: translate,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};

vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

import { JobResourceTable } from '../components/JobResourceTable';
import type { JobResourceRow } from '../types';

function row(over: Partial<JobResourceRow> = {}): JobResourceRow {
  return {
    resourceLogicalId: 'app',
    status: 'created',
    createStatus: 'created',
    rollbackStatus: 'none',
    runtimeResourceId: 'rt-1',
    ...over,
  };
}

describe('a row with no error', () => {
  it('renders no error sub-row and no description association', () => {
    render(<JobResourceTable rows={[row()]} />);
    expect(screen.getByText('app').closest('tr')).not.toHaveAttribute('aria-describedby');
  });
});

describe('a failed row that was rolled back', () => {
  const gone = row({
    status: 'created_inactive',
    createStatus: 'created_inactive',
    rollbackStatus: 'deleted',
    errorCode: 'TEMPLATE-037',
    errorMessage: 'needs a self-hosted model that did not become ready',
  });

  it('drops the advice, which no longer applies to a removed resource', () => {
    render(<JobResourceTable rows={[gone]} />);
    expect(screen.queryByText(/retry the import to turn it on/)).toBeNull();
  });

  it('keeps the code and message as a record of what happened', () => {
    render(<JobResourceTable rows={[gone]} />);
    expect(screen.getByText('TEMPLATE-037')).toBeInTheDocument();
    expect(screen.getByText(/did not become ready/)).toBeInTheDocument();
  });

  it('keeps the advice on a row the rollback could not remove', () => {
    render(<JobResourceTable rows={[{ ...gone, rollbackStatus: 'refused' }]} />);
    expect(screen.getByText(/retry the import to turn it on/)).toBeInTheDocument();
  });
});

describe('a failed row explains itself', () => {
  const inactive = row({
    status: 'created_inactive',
    createStatus: 'created_inactive',
    errorCode: 'TEMPLATE-014',
    errorMessage: 'not activated: the selected integration is missing chat:write',
  });

  it('leads with what to do about it', () => {
    render(<JobResourceTable rows={[inactive]} />);
    expect(
      screen.getByText(
        'The resource was created but not switched on: the integration it uses is missing or lacks the access it needs. Grant the access, then activate it again.'
      )
    ).toBeInTheDocument();
  });

  it('keeps the failing service’s own message, which carries the specifics', () => {
    // The explanation says a permission is missing; only the message says WHICH one.
    render(<JobResourceTable rows={[inactive]} />);
    expect(screen.getByText(/missing chat:write/)).toBeInTheDocument();
  });

  it('keeps the code, in mono', () => {
    render(<JobResourceTable rows={[inactive]} />);
    const code = screen.getByText('TEMPLATE-014');
    expect(code).toBeInTheDocument();
    expect(code.className).toContain('font-mono');
  });

  it('is still associated with its own row for a screen reader', () => {
    render(<JobResourceTable rows={[inactive]} />);
    const tr = screen.getByText('app').closest('tr');
    expect(tr).toHaveAttribute('aria-describedby', 'job-resource-error-app');
    expect(document.getElementById('job-resource-error-app')).toContainElement(
      screen.getByText('TEMPLATE-014')
    );
  });
});

describe('a failure another service refused', () => {
  it('names the service rather than inventing text for its code', () => {
    render(
      <JobResourceTable
        rows={[
          row({
            status: 'failed',
            createStatus: 'failed',
            runtimeResourceId: null,
            errorCode: 'PIPE_009',
            errorMessage: 'input unconnected',
          }),
        ]}
      />
    );
    expect(screen.getByText('The Pipelines service refused this.')).toBeInTheDocument();
    expect(screen.getByText(/input unconnected/)).toBeInTheDocument();
  });
});

describe('a failure with a platform-wide code', () => {
  it('explains the code rather than leaving a bare identifier', () => {
    // `CONFLICT` reached a job row with no explanation because the generated catalog
    // these come from was imported nowhere. Resolved against the real EN file, so this
    // fails if the key is wired to an entry that does not exist.
    render(
      <JobResourceTable
        rows={[
          row({
            status: 'failed',
            createStatus: 'failed',
            runtimeResourceId: null,
            errorCode: 'CONFLICT',
            errorMessage: 'pipeline name taken',
          }),
        ]}
      />
    );
    expect(screen.getByText(/This clashes with something that already exists/)).toBeInTheDocument();
    // And the destination's own message and the code both survive.
    expect(screen.getByText(/pipeline name taken/)).toBeInTheDocument();
    expect(screen.getByText('CONFLICT')).toBeInTheDocument();
  });
});

describe('the plan half of a row', () => {
  const plan = [
    {
      resourceLogicalId: 'app',
      kind: 'pipeline',
      destination: 'pipelines',
      resolvedVersion: '1.3.1',
      declaredVersionRange: '^1.2.0',
      level: 1,
      dependsOn: ['db'],
      variant: null,
    },
  ];

  it('shows what will be created, where, at which version and in what order', () => {
    // On a preview every outcome column is empty, so without this the table said
    // "1 resource, pending" and the thing being agreed to was not on screen.
    render(
      <JobResourceTable rows={[row({ status: 'pending', createStatus: 'pending' })]} plan={plan} />
    );
    expect(screen.getByText('pipelines')).toBeInTheDocument();
    expect(screen.getByText('pipeline')).toBeInTheDocument();
    expect(screen.getByText('1.3.1')).toBeInTheDocument();
  });

  it('renders the level one-based, so it reads as a step rather than an index', () => {
    render(<JobResourceTable rows={[row()]} plan={plan} />);
    // level 1 is the second step.
    const cells = screen.getAllByRole('cell').map((cell) => cell.textContent);
    expect(cells).toContain('2');
  });

  it('names the dependency that put the row where it is', () => {
    render(<JobResourceTable rows={[row()]} plan={plan} />);
    expect(screen.getByText('after db')).toBeInTheDocument();
  });

  it('shows the declared range beside the pin when they differ', () => {
    // The pin is the promise; showing only the resolution hides that a range
    // was ever involved.
    render(<JobResourceTable rows={[row()]} plan={plan} />);
    expect(screen.getByText('(from ^1.2.0)')).toBeInTheDocument();
  });

  it('omits the range when it is the same as the pin', () => {
    render(
      <JobResourceTable rows={[row()]} plan={[{ ...plan[0], declaredVersionRange: '1.3.1' }]} />
    );
    expect(screen.queryByText(/\(from/)).not.toBeInTheDocument();
  });

  it('names the create route only for a destination that has more than one', () => {
    render(
      <JobResourceTable
        rows={[row()]}
        plan={[
          {
            resourceLogicalId: 'app',
            kind: 'schema',
            destination: 'schemas',
            variant: 'asset-schemas',
          },
        ]}
      />
    );
    // A schema filed under the wrong variant is accepted with a 201 and silently
    // mis-filed, so which route is being called is worth showing.
    expect(screen.getByText('asset-schemas')).toBeInTheDocument();
  });

  it('renders no plan columns at all when the plan does not describe every row', () => {
    // A half-populated plan column reads as "this resource has no destination".
    render(
      <JobResourceTable
        rows={[row({ resourceLogicalId: 'app' }), row({ resourceLogicalId: 'other' })]}
        plan={plan}
      />
    );
    expect(screen.queryByText('pipelines')).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Goes to' })).not.toBeInTheDocument();
  });

  it('renders without a plan at all — the rollback confirmation has none', () => {
    render(<JobResourceTable rows={[row()]} />);
    expect(screen.queryByRole('columnheader', { name: 'Goes to' })).not.toBeInTheDocument();
    expect(screen.getByText('app')).toBeInTheDocument();
  });
});

describe('a code the catalog cannot place', () => {
  it('falls back to exactly what the row rendered before — nothing is swallowed', () => {
    render(
      <JobResourceTable
        rows={[
          row({
            status: 'failed',
            createStatus: 'failed',
            errorCode: 'http_503',
            errorMessage: 'destination unreachable',
          }),
        ]}
      />
    );
    expect(screen.getByText('http_503')).toBeInTheDocument();
    expect(screen.getByText(/destination unreachable/)).toBeInTheDocument();
    // No sentence at all, rather than a sentence that says nothing.
    expect(screen.queryByText(/refused this/)).not.toBeInTheDocument();
  });

  it('renders a message with no code', () => {
    render(
      <JobResourceTable
        rows={[row({ status: 'failed', createStatus: 'failed', errorMessage: 'no code here' })]}
      />
    );
    expect(screen.getByText('no code here')).toBeInTheDocument();
  });
});

describe('the update axis', () => {
  it('tints an updated row as a success rather than as neutral', () => {
    // The pill took two axes and resolved from `create_status`, which on an updated
    // resource is still `pending` — so the one row class the whole update surface exists
    // to report rendered grey, indistinguishable from a row that had not started.
    render(
      <JobResourceTable
        rows={[row({ status: 'updated', createStatus: 'pending', updateStatus: 'updated' })]}
      />
    );
    expect(screen.getByText('updated')).toHaveAttribute('data-tier', 'success');
  });

  it('reads a resource the template dropped as a warning, not a failure', () => {
    // It keeps running and nothing failed — but the template no longer maintains it,
    // which is precisely the fact a reader would otherwise never discover.
    render(
      <JobResourceTable
        rows={[row({ status: 'orphaned', createStatus: 'created', updateStatus: 'orphaned' })]}
      />
    );
    expect(screen.getByText('orphaned')).toHaveAttribute('data-tier', 'warning');
  });

  it('reads keeping your own version as a success, not as a problem', () => {
    // The tenant chose it and the platform honoured it. Tinting the safe choice as a
    // problem is how a surface teaches people to avoid it.
    render(
      <JobResourceTable
        rows={[
          row({
            status: 'skipped_kept_mine',
            createStatus: 'created',
            updateStatus: 'skipped_kept_mine',
          }),
        ]}
      />
    );
    expect(screen.getByText('skipped_kept_mine')).toHaveAttribute('data-tier', 'success');
  });

  it('shows a successful outcome’s note without tinting it as an error', () => {
    // "The target version changes nothing here" is the entire explanation for a row that
    // correctly did nothing. Logged but never persisted, the surface showed `unchanged`
    // with no reason and left the user to guess whether they had been skipped.
    render(
      <JobResourceTable
        rows={[
          row({
            status: 'unchanged',
            createStatus: 'created',
            updateStatus: 'unchanged',
            note: 'the target version changes nothing here',
          }),
        ]}
      />
    );
    expect(screen.getByText('the target version changes nothing here')).toBeVisible();
    expect(screen.getByText('unchanged').closest('tr')).not.toHaveAttribute('aria-describedby');
  });
});
