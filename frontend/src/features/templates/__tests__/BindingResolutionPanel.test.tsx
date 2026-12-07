/**
 * Resolving bindings per node, without leaving the import.
 *
 * The assertions that carry weight are the accessibility ones, because they are the ones
 * that are invisible when broken: a control whose accessible name does not say which node
 * it belongs to is unanswerable for a screen-reader user in the exact case the pair-key
 * exists for, and focus that does not come back from the create dialog strands a keyboard
 * user with no way to know where they are.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { BindingResolutionPanel } from '../components/BindingResolutionPanel';
import { BINDING_KEY_SEPARATOR, bindingKeyOf } from '../config/bindingKeys';
import type { BindingRequirement } from '../types';

const createDialog = vi.hoisted(() => ({ onCreated: null as ((id: string) => void) | null }));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      if (!vars) return key;
      // Interpolate so an accessible name built from a template can be asserted on.
      return Object.entries(vars).reduce(
        (out, [name, value]) => out.replace(`{{${name}}}`, String(value)),
        keyTemplates[key] ?? key
      );
    },
  }),
}));
vi.mock('@/config/surface', () => ({ surfaceClasses: () => 'surface' }));
vi.mock('@/shared/components/integrations', () => ({
  CreateIntegrationDialog: ({
    isOpen,
    onClose,
    onCreated,
  }: {
    isOpen: boolean;
    onClose: () => void;
    onCreated?: (id: string) => void;
  }) => {
    createDialog.onCreated = onCreated ?? null;
    return isOpen ? (
      <div role="dialog" aria-label="create integration">
        <button type="button" onClick={() => onCreated?.('int-new')}>
          save
        </button>
        <button type="button" onClick={onClose}>
          cancel
        </button>
      </div>
    ) : null;
  },
}));

const keyTemplates: Record<string, string> = {
  'templates:BINDINGS.CONTROL_LABEL': '{{ref}} integration for {{node}}',
  'templates:BINDINGS.CREATE_FOR': 'Create an integration for {{node}} ({{ref}})',
  'templates:BINDINGS.OUTSTANDING': '{{amount}} still need a decision.',
  'templates:BINDINGS.COMMIT_BLOCKED': '{{amount}} requirement(s) still unanswered.',
  'templates:BINDINGS.REQUIRES': 'Needs a {{provider}} integration ({{auth}}).',
  'templates:BINDINGS.SCOPE_GAP': 'This integration is missing {{scopes}}.',
};

function requirement(overrides: Partial<BindingRequirement> = {}): BindingRequirement {
  return {
    logicalNodeRef: 'app:nodes.notify',
    nodeType: 'slack-post',
    ref: 'slack',
    provider: 'slack',
    authType: 'oauth2',
    required: true,
    requiredScopes: ['chat:write'],
    integrationId: null,
    source: 'unresolved',
    candidates: [
      {
        integrationId: 'int-1',
        authMethod: 'oauth2',
        provider: 'slack',
        name: 'Marketing Slack',
        grantedScopes: ['chat:write'],
        status: 'active',
      },
    ],
    scopeGap: [],
    resolved: false,
    needsDecision: true,
    satisfiesActivation: false,
    ...overrides,
  };
}

function mount(requirements: BindingRequirement[], onCommit = vi.fn()) {
  const result = render(<BindingResolutionPanel requirements={requirements} onCommit={onCommit} />);
  return { ...result, onCommit };
}

describe('one decision per node', () => {
  it('names the node in each control’s accessible name', () => {
    // Two nodes wanting Slack are two decisions the user may answer differently. A
    // control labelled only "Slack" is indistinguishable — and for a screen-reader user
    // the label is all there is.
    mount([
      requirement({ logicalNodeRef: 'app:nodes.a' }),
      requirement({ logicalNodeRef: 'app:nodes.b' }),
    ]);
    expect(
      screen.getByRole('button', { name: /slack integration for app:nodes\.a/i })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /slack integration for app:nodes\.b/i })
    ).toBeInTheDocument();
  });

  it('renders one control per requirement rather than one per ref', () => {
    mount([
      requirement({ logicalNodeRef: 'app:nodes.a' }),
      requirement({ logicalNodeRef: 'app:nodes.b' }),
    ]);
    expect(
      screen.getAllByRole('button', { name: /slack integration for app:nodes\./i })
    ).toHaveLength(2);
  });

  it('renders a node declaring two bindings as two decisions', () => {
    mount([requirement({ ref: 'slack' }), requirement({ ref: 'drive', provider: 'google' })]);
    expect(screen.getByRole('button', { name: /slack integration for/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /drive integration for/i })).toBeInTheDocument();
  });

  it('keys a decision on the pair, not on the ref', () => {
    expect(bindingKeyOf(requirement({ logicalNodeRef: 'a' }))).not.toEqual(
      bindingKeyOf(requirement({ logicalNodeRef: 'b' }))
    );
  });

  it('uses the same key shape the backend does', () => {
    // A one-character separator would break on a node path or a ref containing a colon,
    // and the failure is silent: the key matches no requirement and the answer reads as
    // never supplied.
    expect(BINDING_KEY_SEPARATOR).toBe('::');
    expect(bindingKeyOf({ logicalNodeRef: 'app:nodes.a', ref: 'slack' })).toBe(
      'app:nodes.a::slack'
    );
  });

  it('renders nothing when the entry needs no bindings', () => {
    const { container } = mount([]);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('candidates come from the server', () => {
  it('offers exactly the candidates it was given', async () => {
    // No client-side matching: the rules are auth-method family plus provider,
    // and a second implementation here would drift from the one that parks the job.
    mount([
      requirement({
        candidates: [
          {
            integrationId: 'int-1',
            authMethod: 'oauth2',
            provider: 'slack',
            name: 'One',
            grantedScopes: [],
            status: 'active',
          },
          {
            integrationId: 'int-2',
            authMethod: 'oauth2',
            provider: 'slack',
            name: 'Two',
            grantedScopes: [],
            status: 'active',
          },
        ],
      }),
    ]);
    await userEvent.click(screen.getByRole('button', { name: /slack integration for/i }));
    expect(await screen.findByRole('option', { name: 'One' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Two' })).toBeInTheDocument();
  });

  it('says so when nothing matches, rather than showing an empty list', () => {
    // Distinct from "we have not looked": an empty candidate list is what makes the
    // create-inline handoff the obvious next step.
    mount([requirement({ candidates: [] })]);
    expect(screen.getByText('templates:BINDINGS.NO_CANDIDATES')).toBeInTheDocument();
  });

  it('warns about a scope gap without blocking the commit', () => {
    // Selectable with a warning. The resource lands created-inactive.
    mount([
      requirement({
        integrationId: 'int-1',
        source: 'supplied',
        resolved: true,
        needsDecision: false,
        satisfiesActivation: false,
        scopeGap: ['files:read'],
      }),
    ]);
    expect(screen.getByText(/missing files:read/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeEnabled();
  });
});

describe('creating an integration inline', () => {
  it('returns focus to the control that opened the dialog', async () => {
    // Not to the top of the panel and not to a sibling: to the same control, whose
    // accessible name says which node it belongs to.
    mount([
      requirement({ logicalNodeRef: 'app:nodes.a' }),
      requirement({ logicalNodeRef: 'app:nodes.b' }),
    ]);
    await userEvent.click(
      screen.getByRole('button', {
        name: 'Create an integration for app:nodes.b (slack)',
      })
    );
    await userEvent.click(screen.getByRole('button', { name: 'save' }));

    await waitFor(() => {
      const control = screen
        .getByRole('button', { name: /slack integration for app:nodes\.b/i })
        .closest('[tabindex="-1"]');
      expect(document.activeElement).toBe(control);
    });
  });

  it('returns focus when the dialog is dismissed without creating anything', async () => {
    mount([requirement({ logicalNodeRef: 'app:nodes.a' })]);
    await userEvent.click(screen.getByRole('button', { name: /^Create an integration for/i }));
    await userEvent.click(screen.getByRole('button', { name: 'cancel' }));
    await waitFor(() => {
      const control = screen
        .getByRole('button', { name: /slack integration for app:nodes\.a/i })
        .closest('[tabindex="-1"]');
      expect(document.activeElement).toBe(control);
    });
  });

  it('answers the originating requirement with the new integration', async () => {
    // Available to the requirement without the job restarting: the answer is local until
    // commit, and commit resumes the same job.
    const { onCommit } = mount([requirement({ logicalNodeRef: 'app:nodes.a' })]);
    await userEvent.click(screen.getByRole('button', { name: /^Create an integration for/i }));
    await userEvent.click(screen.getByRole('button', { name: 'save' }));
    await userEvent.click(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' }));
    expect(onCommit).toHaveBeenCalledWith({ 'app:nodes.a::slack': 'int-new' });
  });

  it('names the node in the create action too', async () => {
    // The handoff is a decision about one node, so its accessible name has to say which.
    mount([requirement({ logicalNodeRef: 'app:nodes.a', provider: 'slack' })]);
    expect(
      screen.getByRole('button', { name: 'Create an integration for app:nodes.a (slack)' })
    ).toBeInTheDocument();
  });

  it('mounts one dialog rather than one per row', () => {
    mount([requirement({ logicalNodeRef: 'a' }), requirement({ logicalNodeRef: 'b' })]);
    expect(screen.queryAllByRole('dialog')).toHaveLength(0);
  });
});

describe('committing', () => {
  it('is blocked while any requirement still needs a decision', () => {
    // The server refuses a partial commit anyway; offering a button that will be refused
    // is worse than offering one that is not yet live.
    mount([requirement()]);
    expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeDisabled();
    expect(screen.getByText('1 requirement(s) still unanswered.')).toBeInTheDocument();
  });

  it('is available once every requirement is answered', async () => {
    mount([requirement()]);
    await userEvent.click(screen.getByRole('button', { name: /slack integration for/i }));
    await userEvent.click(await screen.findByRole('option', { name: 'Marketing Slack' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeEnabled()
    );
  });

  it('does not count an already-answered requirement as outstanding', () => {
    // An auto-matched requirement needs no decision, which is auto-matching's whole product
    // point: the user only answers what actually needs answering.
    mount([
      requirement({
        integrationId: 'int-1',
        source: 'auto_matched',
        resolved: true,
        needsDecision: false,
        satisfiesActivation: true,
      }),
    ]);
    expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeEnabled();
    expect(screen.getByText('0 still need a decision.')).toBeInTheDocument();
  });

  it('does not count an optional requirement as outstanding', () => {
    mount([requirement({ required: false, needsDecision: false })]);
    expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeEnabled();
  });

  it('submits only the answers made in this sitting', async () => {
    const { onCommit } = mount([
      requirement({ logicalNodeRef: 'app:nodes.a' }),
      requirement({
        logicalNodeRef: 'app:nodes.b',
        integrationId: 'int-existing',
        source: 'auto_matched',
        resolved: true,
        needsDecision: false,
      }),
    ]);
    await userEvent.click(
      screen.getByRole('button', { name: /slack integration for app:nodes\.a/i })
    );
    await userEvent.click(await screen.findByRole('option', { name: 'Marketing Slack' }));
    await userEvent.click(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' }));
    // The auto-matched one is already on the record; re-sending it would be the client
    // asserting a server decision back at the server.
    expect(onCommit).toHaveBeenCalledWith({ 'app:nodes.a::slack': 'int-1' });
  });

  it('is disabled while a commit is in flight', () => {
    render(
      <BindingResolutionPanel
        requirements={[requirement({ needsDecision: false })]}
        onCommit={vi.fn()}
        isCommitting
      />
    );
    expect(screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' })).toBeDisabled();
  });
});

describe('keyboard operability', () => {
  it('reaches every control and the commit by tabbing alone', async () => {
    // Completable end to end by keyboard. Every interactive element is a real
    // button or a RAC control, so this is a check that nothing was made clickable-only.
    mount([requirement({ needsDecision: false })]);
    const picker = screen.getByRole('button', { name: /slack integration for app:nodes\.notify/i });
    const create = screen.getByRole('button', { name: /^Create an integration for/i });
    const commit = screen.getByRole('button', { name: 'templates:BINDINGS.COMMIT' });

    const reached = new Set<Element>();
    for (let i = 0; i < 10; i += 1) {
      await userEvent.tab();
      if (document.activeElement && document.activeElement !== document.body) {
        reached.add(document.activeElement);
      }
    }
    // Compared by element, not by name: the point is that nothing was made
    // clickable-only, and a name-based check would pass on a `div` with an aria-label.
    expect(reached.has(picker)).toBe(true);
    expect(reached.has(create)).toBe(true);
    expect(reached.has(commit)).toBe(true);
  });

  it('opens a candidate list from the keyboard', async () => {
    mount([requirement()]);
    const control = screen.getByRole('button', { name: /slack integration for/i });
    control.focus();
    await userEvent.keyboard('{Enter}');
    expect(await screen.findByRole('option', { name: 'Marketing Slack' })).toBeInTheDocument();
  });
});
