/**
 * `Workflow` is this app's name for the backend `pipelines` resource.
 *
 * The backend has no `workflows` resource: its system permission sets issue
 * `pipelines:read`, `pipelines.executions:list`, `pipelines:execute`, …, and the
 * Workflows routes, left-menu section and `usePipelinePermissions` all gate on
 * the `Workflow` subject. Until `pipelines:*` lit `Workflow` up, every
 * non-wildcard role saw "Access Denied" on the whole Workflows area while the
 * API served it the reads — observed on a deployed environment with a
 * system-viewer user. These scopes are the REAL claims such a user's token
 * carried.
 */

import { describe, it, expect } from 'vitest';
import { createAbilityFor } from '../ability';
import { createUser } from './fixtures';
import { Actions, Subjects } from '../constants';
import { subjectsForResource, mapBackendPermission } from '../utils/permissionMapping';

const SYSTEM_VIEWER_SCOPES = [
  'assets:list',
  'assets:read',
  'collections:list',
  'collections:read',
  'nodes:read',
  'pipelines.executions:list',
  'pipelines:list',
  'pipelines:read',
  'prompts:list',
  'prompts:read',
  'search:read',
];

const SYSTEM_EDITOR_EXTRAS = ['pipelines:execute', 'pipelines:read_logs', 'pipelines.costs:read'];

describe('pipelines:* grants light up the Workflow subject', () => {
  it('maps the exact resource to both Pipeline and Workflow', () => {
    expect(subjectsForResource('pipelines')).toEqual(['Pipeline', 'Workflow']);
    // The primary mapping is unchanged for callers that resolve one subject.
    expect(mapBackendPermission('pipelines:read')).toEqual({ action: 'read', subject: 'Pipeline' });
  });

  it('a hierarchy wildcard over pipelines carries the alias too', () => {
    expect(subjectsForResource('pipelines.*')).toEqual(
      expect.arrayContaining(['Pipeline', 'Workflow', 'PipelineExecution'])
    );
  });

  it('a system Viewer can read Workflows but not run, edit or redrive them', () => {
    const ability = createAbilityFor(createUser({ scopes: SYSTEM_VIEWER_SCOPES }));
    expect(ability.can(Actions.READ, Subjects.WORKFLOW)).toBe(true);
    expect(ability.can(Actions.EXECUTE, Subjects.WORKFLOW)).toBe(false);
    expect(ability.can(Actions.UPDATE, Subjects.WORKFLOW)).toBe(false);
    expect(ability.can(Actions.READ_LOGS, Subjects.WORKFLOW)).toBe(false);
    // Sub-resources keep their own subjects: no accidental bleed.
    expect(ability.can(Actions.READ, Subjects.PIPELINE_COST)).toBe(false);
  });

  it('a system Editor gains execute and log reads through the same alias', () => {
    const ability = createAbilityFor(
      createUser({ scopes: [...SYSTEM_VIEWER_SCOPES, ...SYSTEM_EDITOR_EXTRAS] })
    );
    expect(ability.can(Actions.EXECUTE, Subjects.WORKFLOW)).toBe(true);
    expect(ability.can(Actions.READ_LOGS, Subjects.WORKFLOW)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.PIPELINE_COST)).toBe(true);
  });

  it('a user with no pipelines grant still sees nothing', () => {
    const ability = createAbilityFor(createUser({ scopes: ['assets:read'] }));
    expect(ability.can(Actions.READ, Subjects.WORKFLOW)).toBe(false);
  });
});
