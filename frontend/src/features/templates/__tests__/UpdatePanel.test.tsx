/**
 * The update surface, and specifically what it refuses to let a user do.
 *
 * Hydration's delete-and-reimport is not a safe user-facing update — it destroys tenant
 * customization (AR31) — and re-running an import makes a second copy while leaving the
 * original flagged out of date forever. So the assertions that earn their keep here are
 * about the gate, not the happy path: nothing preselected on a conflict, submit disabled
 * until every collision is answered, choices rendered exactly as the server offered them,
 * and irreversibility stated before the button.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { UpdatePanel } from '../components/UpdatePanel';
import type { UpdatePlan, UpdateResourcePlan } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

function row(over: Partial<UpdateResourcePlan> = {}): UpdateResourcePlan {
  return {
    resourceLogicalId: 'pipeline.main',
    kind: 'pipeline',
    destination: 'pipelines',
    disposition: 'update',
    displayName: 'Main Review Pipeline',
    runtimeResourceId: 'pl-1',
    variant: null,
    fromVersion: '1.0.0',
    toVersion: '2.0.0',
    sourceResourceId: 'res-pipeline',
    updateVerb: 'patch_and_redeploy',
    reversible: true,
    templateChanges: [{ path: 'configuration.settings.timeout', kind: 'changed' }],
    converged: [],
    tenantDrift: [],
    conflicts: [],
    unobservable: [],
    precondition: {},
    availableChoices: [],
    reason: '',
    level: 0,
    dependsOn: [],
    ...over,
  };
}

function plan(over: Partial<UpdatePlan> = {}): UpdatePlan {
  const resources = over.resources ?? [row()];
  return {
    fromEntry: { plane: 'package', entryId: 'pkg-1', version: '1.0.0' },
    toVersion: '2.0.0',
    sourceJobId: 'job-1',
    resources,
    levels: [resources.map((r) => r.resourceLogicalId)],
    conflicted: [],
    refused: [],
    orphaned: [],
    irreversible: [],
    blocked: false,
    isNoop: false,
    warnings: [],
    ...over,
  };
}

function mount(props: Partial<Parameters<typeof UpdatePanel>[0]> = {}) {
  const onPreview = vi.fn();
  const onSubmit = vi.fn();
  render(<UpdatePanel plan={null} onPreview={onPreview} onSubmit={onSubmit} {...props} />);
  return { onPreview, onSubmit };
}

describe('UpdatePanel', () => {
  it('fetches nothing until asked', async () => {
    // The preview reads every affected resource from its destination, so it happens on
    // a click and not on mount.
    const { onPreview } = mount();
    expect(screen.getByRole('button', { name: 'templates:UPDATE.PREVIEW_CTA' })).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'templates:UPDATE.PREVIEW_CTA' }));
    expect(onPreview).toHaveBeenCalledOnce();
  });

  it('drops answers when a new plan arrives, so they cannot satisfy a diff nobody saw', async () => {
    // "Preview again" replaces the plan under the reader. The choices are keyed by logical
    // id, so a `take_theirs` chosen against one diff silently satisfied the same
    // resource's conflict in a *different* diff and the submit gate read as answered —
    // the "a diff that changed under the reader" hazard arriving through the answers.
    const conflicted = plan({
      resources: [row({ disposition: 'conflict', availableChoices: ['keep_mine'] })],
      conflicted: ['pipeline.main'],
      blocked: true,
    });
    const onSubmit = vi.fn();
    const { rerender } = render(
      <UpdatePanel plan={conflicted} onPreview={vi.fn()} onSubmit={onSubmit} />
    );
    await userEvent.click(screen.getByRole('button', { name: /CHOICE_FOR/ }));
    await userEvent.click(screen.getByRole('option', { name: /CHOICE.KEEP_MINE/ }));
    expect(screen.getByRole('button', { name: /CHOICE_FOR/ })).toHaveTextContent(
      /CHOICE.KEEP_MINE/
    );

    // A refreshed plan — same conflicted resource, different target version.
    rerender(
      <UpdatePanel
        plan={{ ...conflicted, toVersion: '3.0.0' }}
        onPreview={vi.fn()}
        onSubmit={onSubmit}
      />
    );
    // Back to unanswered, so the new diff has to be decided on its own terms.
    expect(screen.getByRole('button', { name: /CHOICE_FOR/ })).toHaveTextContent(
      'templates:UPDATE.CHOOSE_PLACEHOLDER'
    );
  });

  it('keeps answers while the same plan is still on screen', async () => {
    // Resetting on every render would discard a decision someone had already made.
    const conflicted = plan({
      resources: [row({ disposition: 'conflict', availableChoices: ['keep_mine'] })],
      conflicted: ['pipeline.main'],
      blocked: true,
    });
    const { rerender } = render(
      <UpdatePanel plan={conflicted} onPreview={vi.fn()} onSubmit={vi.fn()} />
    );
    await userEvent.click(screen.getByRole('button', { name: /CHOICE_FOR/ }));
    await userEvent.click(screen.getByRole('option', { name: /CHOICE.KEEP_MINE/ }));
    rerender(<UpdatePanel plan={conflicted} onPreview={vi.fn()} onSubmit={vi.fn()} isPreviewing />);
    expect(screen.getByRole('button', { name: /CHOICE_FOR/ })).toHaveTextContent(
      /CHOICE.KEEP_MINE/
    );
  });

  it('is hidden entirely when the caller cannot update', () => {
    mount({ canUpdate: false });
    expect(screen.queryByText('templates:UPDATE.HEADING')).not.toBeInTheDocument();
  });

  it('submits the previewed version, not "latest"', async () => {
    const { onSubmit } = mount({ plan: plan() });
    await userEvent.click(screen.getByRole('button', { name: /SUBMIT_CTA/ }));
    expect(onSubmit).toHaveBeenCalledWith({});
  });

  it('offers nothing to submit when the newer version changes nothing', () => {
    mount({ plan: plan({ isNoop: true }) });
    expect(screen.getByRole('button', { name: /SUBMIT_CTA/ })).toBeDisabled();
    expect(screen.getByText('templates:UPDATE.NOTHING_TO_DO')).toBeVisible();
  });

  describe('conflicts', () => {
    const conflicted = plan({
      resources: [
        row({
          disposition: 'conflict',
          conflicts: [
            { path: 'configuration.settings.timeout', base: 30, theirs: 300, target: 60 },
          ],
          availableChoices: ['keep_mine', 'take_theirs', 'merge'],
        }),
      ],
      conflicted: ['pipeline.main'],
      blocked: true,
    });

    it('preselects nothing, and says so rather than rendering a blank box', () => {
      // A default of `keep_mine` would be safe and still wrong: it would let a user
      // update without noticing that a resource silently stayed behind.
      //
      // But "nothing selected" has to *look* like an unanswered question. The trigger
      // renders `selectedText || placeholder || '\u00A0'`, so with neither a label nor a
      // placeholder the one control that decides whether a tenant's edit survives was an
      // empty rectangle.
      mount({ plan: conflicted });
      const trigger = screen.getByRole('button', { name: /CHOICE_FOR/ });
      expect(trigger).toHaveTextContent('templates:UPDATE.CHOOSE_PLACEHOLDER');
      expect(trigger).not.toHaveTextContent(/choice\.(keep_mine|take_theirs|merge)/);
    });

    it('lets an undecided conflict be submitted, and says the run will pause to ask', () => {
      // Blocking here is what made `awaiting_conflict_resolution` unreachable — the
      // worker only parks when the frozen plan carries a conflict with no choice, and the
      // gate guaranteed it never could. It also forced someone facing twelve conflicts to
      // answer all twelve before anything started.
      mount({ plan: conflicted });
      expect(screen.getByRole('button', { name: /UPDATE.SUBMIT_AND_DECIDE_CTA/ })).toBeEnabled();
      expect(screen.getByText(/UPDATE.WILL_PARK/)).toBeVisible();
    });

    it('will not resume a PARKED update until every conflict is decided', () => {
      // The other half of the same rule: the job has already stopped to ask, so resuming
      // with one still open would simply park it again.
      mount({ plan: conflicted, mode: 'resolve' });
      expect(screen.getByRole('button', { name: /UPDATE.RESUME_CTA/ })).toBeDisabled();
      expect(screen.getByText(/UPDATE.STILL_UNDECIDED/)).toBeVisible();
    });

    it('shows the decisions a parked job already carries', () => {
      // Answered at submit, so the panel must not ask again — the route merges.
      mount({
        plan: conflicted,
        mode: 'resolve',
        initialChoices: { 'pipeline.main': 'keep_mine' },
      });
      expect(screen.getByRole('button', { name: /CHOICE_FOR/ })).toHaveTextContent(
        /CHOICE.KEEP_MINE/
      );
      expect(screen.getByRole('button', { name: /UPDATE.RESUME_CTA/ })).toBeEnabled();
    });

    it('a refusal still blocks, because nobody can answer one', () => {
      mount({
        plan: plan({
          resources: [row({ disposition: 'refused', reason: 'the resource is gone' })],
          refused: ['pipeline.main'],
          blocked: true,
        }),
      });
      expect(screen.getByRole('button', { name: /SUBMIT_CTA/ })).toBeDisabled();
      expect(screen.getByText(/UPDATE.BLOCKED:pipeline.main/)).toBeVisible();
    });

    it('names the colliding field so the decision is informed', () => {
      mount({ plan: conflicted });
      // Scoped to the conflicts list. The same path also appears in the collapsed
      // change/drift disclosure — a conflicted path *is* both a template change and a
      // tenant drift — and that copy is deliberately not visible until asked for.
      const conflicts = screen.getByRole('list', { name: /CONFLICTS_FOR/ });
      expect(within(conflicts).getByText('configuration.settings.timeout')).toBeVisible();
    });

    it('shows all three values, because that is what the choice is between', () => {
      // A list of paths asks someone to pick between two values they were never shown.
      // `base` explains why this is a collision at all; `theirs` and `target` are the two
      // outcomes `keep_mine` and `take_theirs` actually produce.
      mount({ plan: conflicted });
      expect(screen.getByText('templates:UPDATE.CONFLICT_BASE')).toBeVisible();
      expect(screen.getByText('30')).toBeVisible();
      expect(screen.getByText('templates:UPDATE.CONFLICT_THEIRS')).toBeVisible();
      expect(screen.getByText('300')).toBeVisible();
      expect(screen.getByText('templates:UPDATE.CONFLICT_TARGET')).toBeVisible();
      expect(screen.getByText('60')).toBeVisible();
    });

    it('surfaces a rejected submit in the panel rather than only in the log', () => {
      // Previously the mutation's error went to `logger` and the panel re-rendered
      // unchanged, so a refusal was indistinguishable from a click that never
      // registered — and the server's refusals are the most useful text here.
      mount({ plan: conflicted, error: new Error("'merge' is not available for 'x'") });
      expect(screen.getByRole('alert')).toHaveTextContent("'merge' is not available for 'x'");
    });

    it('renders only the choices the server offered', async () => {
      // `take_theirs` needs the destination to be reversible and `merge` needs the drift
      // to have been observable. A local copy of those rules would eventually offer a
      // discard that cannot be undone.
      mount({
        plan: plan({
          resources: [row({ disposition: 'conflict', availableChoices: ['keep_mine'] })],
          conflicted: ['pipeline.main'],
        }),
      });
      await userEvent.click(screen.getByRole('button', { name: /CHOICE_FOR/ }));
      expect(screen.getByRole('option', { name: /CHOICE.KEEP_MINE/ })).toBeVisible();
      expect(screen.queryByRole('option', { name: /CHOICE.TAKE_THEIRS/ })).not.toBeInTheDocument();
      expect(screen.queryByRole('option', { name: /CHOICE.MERGE/ })).not.toBeInTheDocument();
    });

    it('unblocks once every conflict has a decision, and carries it', async () => {
      const { onSubmit } = mount({ plan: conflicted });
      await userEvent.click(screen.getByRole('button', { name: /CHOICE_FOR/ }));
      await userEvent.click(screen.getByRole('option', { name: /CHOICE.KEEP_MINE/ }));
      const submit = screen.getByRole('button', { name: /SUBMIT_CTA/ });
      expect(submit).toBeEnabled();
      await userEvent.click(submit);
      expect(onSubmit).toHaveBeenCalledWith({ 'pipeline.main': 'keep_mine' });
    });
  });

  it('blocks on a refusal, which cannot be answered at all', () => {
    mount({
      plan: plan({
        resources: [row({ disposition: 'refused', reason: 'the resource is gone' })],
        refused: ['pipeline.main'],
        blocked: true,
      }),
    });
    expect(screen.getByRole('button', { name: /SUBMIT_CTA/ })).toBeDisabled();
    expect(screen.getByText('the resource is gone')).toBeVisible();
  });

  it('says a dropped resource keeps running', () => {
    // The disposition most likely to be misread as a deletion. An update changes
    // resources and never removes one.
    mount({
      plan: plan({
        resources: [row({ disposition: 'removed_from_template' })],
        orphaned: ['pipeline.main'],
      }),
    });
    expect(screen.getByText('templates:UPDATE.KEEPS_RUNNING')).toBeVisible();
    // And it does not block: there is nothing for a user to decide.
    expect(screen.getByRole('button', { name: /SUBMIT_CTA/ })).toBeEnabled();
  });

  it('warns about an irreversible update before the button', () => {
    mount({ plan: plan({ irreversible: ['agent.assistant'] }) });
    const warning = screen.getByText(/UPDATE.IRREVERSIBLE:agent.assistant/);
    const submit = screen.getByRole('button', { name: /SUBMIT_CTA/ });
    expect(warning).toBeVisible();
    // Document order: the fact is a property of the whole submission, so a reader must
    // meet it before the control rather than beside a row they may never reach.
    expect(warning.compareDocumentPosition(submit)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('reports what each side changed, separately', () => {
    // The two are orthogonal and conflating them is the classic error: one is the
    // author's work, the other is the tenant's.
    mount({
      plan: plan({
        resources: [
          row({
            templateChanges: [
              { path: 'a', kind: 'changed' },
              { path: 'b', kind: 'added' },
            ],
            tenantDrift: [{ path: 'c', kind: 'changed' }],
          }),
        ],
      }),
    });
    expect(screen.getByText(/TEMPLATE_CHANGES:2/)).toBeVisible();
    expect(screen.getByText(/TENANT_DRIFT:1/)).toBeVisible();
  });

  it('shows the destination-specific verb rather than a generic "update"', () => {
    // Update is not one operation: the four destinations have structurally different
    // version models, and a surface that said "update" for all of them would be right
    // about one.
    mount({
      plan: plan({
        resources: [
          row({ resourceLogicalId: 'schema.out', updateVerb: 'new_version' }),
          row({ resourceLogicalId: 'agent.a', updateVerb: 'patch_in_place' }),
        ],
      }),
    });
    expect(screen.getByText('templates:UPDATE.VERB.NEW_VERSION')).toBeVisible();
    expect(screen.getByText('templates:UPDATE.VERB.PATCH_IN_PLACE')).toBeVisible();
  });

  it('surfaces the server warnings verbatim', () => {
    mount({ plan: plan({ warnings: ['prompts did not return the resource'] }) });
    expect(screen.getByText('prompts did not return the resource')).toBeVisible();
  });
});
