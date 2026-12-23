/**
 * Who made a link: the relationship table's "Linked" cell.
 *
 * It used to print `createdBy`, a bare actor id, so a pipeline-made link read
 * `09f0a099-345c-…`. These pin that the cell names the actor and never prints the id.
 */

import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

let denied = new Set<string>();
const directoryEnabled = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: (_action: string, subject: string) => !denied.has(subject) }),
}));
vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: (options?: { enabled?: boolean }) => {
    directoryEnabled(options?.enabled);
    return options?.enabled === false
      ? { data: undefined }
      : {
          data: {
            data: {
              items: [{ userId: 'u-maria', givenName: 'Maria', familyName: 'Ruiz', email: 'm@x' }],
            },
          },
        };
  },
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    search,
    ...rest
  }: {
    children: React.ReactNode;
    to: string;
    search?: Record<string, string>;
  } & Record<string, unknown>) => (
    <a
      href={`${to}?${new URLSearchParams(search).toString()}`}
      data-testid={rest['data-testid'] as string}
      title={rest.title as string}
    >
      {children}
    </a>
  ),
}));

import type { RelationshipLinkedBy, RelationshipSectionRow } from '../../api';
import { RelationshipProvenance } from '../relationships/RelationshipChrome';
import { linkedByLabel, linkedByNeedsDirectory } from '../relationships/relationshipSectionModel';

const PIPELINE_ID = '09f0a099-345c-4464-9a8f-d28b2c78262d';

function row(
  linkedBy: RelationshipLinkedBy | null | undefined,
  createdBy: string | null = PIPELINE_ID
): RelationshipSectionRow {
  return {
    relationshipId: 'rel-1',
    createdAt: '2026-12-13T01:02:20Z',
    createdBy,
    linkedBy,
  } as unknown as RelationshipSectionRow;
}

const actor = (overrides: Partial<RelationshipLinkedBy>): RelationshipLinkedBy => ({
  type: 'pipeline',
  id: PIPELINE_ID,
  name: '',
  executionId: '',
  ...overrides,
});

function mount(subject: RelationshipSectionRow) {
  const { container } = render(
    <QueryClientProvider client={new QueryClient()}>
      <RelationshipProvenance row={subject} />
    </QueryClientProvider>
  );
  return container;
}

beforeEach(() => {
  denied = new Set();
  directoryEnabled.mockClear();
});

describe('linkedByLabel', () => {
  const directory = (id: string) => ({ 'u-maria': 'Maria Ruiz', 'u-gone': '' })[id];

  it('names a pipeline with its run', () => {
    expect(
      linkedByLabel(row(actor({ name: ' Live interviews ', executionId: 'exec-9' })), directory)
    ).toEqual({ kind: 'pipeline', name: 'Live interviews', executionId: 'exec-9' });
  });

  it('names an agent', () => {
    expect(linkedByLabel(row(actor({ type: 'agent', name: 'Curator' })), directory)).toEqual({
      kind: 'agent',
      name: 'Curator',
    });
  });

  it('resolves a person, a removed account and an unknowable one differently', () => {
    const person = (id: string) => linkedByLabel(row(actor({ type: 'user', id })), directory);
    expect(person('u-maria')).toEqual({ kind: 'person', name: 'Maria Ruiz' });
    expect(person('u-gone')).toEqual({ kind: 'person', name: '' });
    expect(person('u-other')).toEqual({ kind: 'person', name: undefined });
    expect(linkedByLabel(row(actor({ type: 'api_key', id: 'u-maria' })), directory).kind).toBe(
      'person'
    );
  });

  it('uses the name the server gave for a person, before and without the directory', () => {
    // A reader who may not list the tenant's users has no directory at all.
    const noDirectory = () => undefined;
    const named = actor({ type: 'user', id: 'u-other', name: ' Ada Example ' });
    expect(linkedByLabel(row(named), noDirectory)).toEqual({ kind: 'person', name: 'Ada Example' });
    // And the server's name wins over the directory's for the same id.
    const both = actor({ type: 'user', id: 'u-maria', name: 'Maria R.' });
    expect(linkedByLabel(row(both), directory)).toEqual({ kind: 'person', name: 'Maria R.' });
  });

  it.each(['system', 'service', 'connector', 'something-new'])(
    'reads %s as the platform',
    (type) => {
      expect(linkedByLabel(row(actor({ type })), directory)).toEqual({ kind: 'system' });
    }
  );

  it('treats an unnamed id as a person only when the directory knows it', () => {
    expect(linkedByLabel(row(null, 'u-maria'), directory)).toEqual({
      kind: 'person',
      name: 'Maria Ruiz',
    });
    // Not a known person: most likely a pipeline's id. Unknown, never the id.
    expect(linkedByLabel(row(null, PIPELINE_ID), directory)).toEqual({ kind: 'unknown' });
    expect(linkedByLabel(row(undefined, null), directory)).toEqual({ kind: 'unknown' });
    // A removed account's '' is not a name either.
    expect(linkedByLabel(row(null, 'u-gone'), directory)).toEqual({ kind: 'unknown' });
  });

  it('asks for the directory only when the writer is, or may be, a person', () => {
    expect(linkedByNeedsDirectory(row(actor({ type: 'pipeline' })))).toBe(false);
    expect(linkedByNeedsDirectory(row(actor({ type: 'system' })))).toBe(false);
    expect(linkedByNeedsDirectory(row(actor({ type: 'user' })))).toBe(true);
    // A person the server already named costs no directory read.
    expect(linkedByNeedsDirectory(row(actor({ type: 'user', name: 'Ada Example' })))).toBe(false);
    expect(linkedByNeedsDirectory(row(null))).toBe(true);
  });
});

describe('RelationshipProvenance', () => {
  it('names a pipeline as a link to its run, with the id only as a hover title', () => {
    const container = mount(row(actor({ name: 'Live interviews', executionId: 'exec-9' })));
    const link = screen.getByTestId('relationship-linked-by-run-rel-1');
    expect(link).toHaveTextContent('ACTIVITY.ACTOR_PIPELINE:{"name":"Live interviews"}');
    expect(link).toHaveAttribute('href', '/workflows/executions?executionId=exec-9');
    expect(link).toHaveAttribute('title', PIPELINE_ID);
    expect(container.textContent).not.toContain(PIPELINE_ID);
    // A pipeline's name needs no directory.
    expect(directoryEnabled).toHaveBeenLastCalledWith(false);
  });

  it('names a pipeline as plain text for a caller who may not open runs', () => {
    denied = new Set(['PipelineExecution']);
    const container = mount(row(actor({ name: 'Live interviews', executionId: 'exec-9' })));
    expect(screen.queryByTestId('relationship-linked-by-run-rel-1')).not.toBeInTheDocument();
    expect(container).toHaveTextContent('ACTIVITY.ACTOR_PIPELINE:{"name":"Live interviews"}');
  });

  it('says "a pipeline" when the stamp recorded no name, not "Pipeline " and not the id', () => {
    const container = mount(row(actor({})));
    expect(container).toHaveTextContent('VIEW_RENDERER.LINKED_BY_PIPELINE');
    expect(container.textContent).not.toContain('ACTIVITY.ACTOR_PIPELINE');
    expect(container.textContent).not.toContain(PIPELINE_ID);
  });

  it('names an agent, a person, a former user and the platform', () => {
    expect(mount(row(actor({ type: 'agent', name: 'Curator' })))).toHaveTextContent(
      'ACTIVITY.ACTOR_AGENT:{"name":"Curator"}'
    );
    expect(mount(row(actor({ type: 'agent' })))).toHaveTextContent('VIEW_RENDERER.LINKED_BY_AGENT');
    expect(mount(row(actor({ type: 'user', id: 'u-maria' }), 'u-maria'))).toHaveTextContent(
      'Maria Ruiz'
    );
    expect(mount(row(actor({ type: 'user', id: 'u-left' }), 'u-left'))).toHaveTextContent(
      'ACTIVITY.ACTOR_FORMER_USER'
    );
    expect(mount(row(actor({ type: 'system', id: 'svc' }), 'svc'))).toHaveTextContent(
      'ACTIVITY.ACTOR_SYSTEM'
    );
  });

  it('says the author is unknown for an id nothing can name', () => {
    const container = mount(row(null));
    expect(container).toHaveTextContent('VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR');
    expect(container.textContent).not.toContain(PIPELINE_ID);
  });

  it('keeps the date line', () => {
    expect(mount(row(actor({ name: 'x' })))).toHaveTextContent(
      'VIEW_RENDERER.RELATIONSHIP_LINKED_ON'
    );
  });
});
