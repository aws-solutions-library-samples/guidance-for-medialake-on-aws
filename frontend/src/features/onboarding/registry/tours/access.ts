/**
 * "Who can do what" — the tenant-setup tour for people and access: users, teams,
 * permission sets, and the activity log that records changes to them.
 *
 * Access in Media Lake is permission-set driven: a set is a list of allowed
 * actions, a team carries sets, and a user gets the union of their teams' sets
 * (plus any set assigned to them directly). The tour follows that order. The one
 * interactive step opens the Create User dialog — nothing is sent until the admin
 * submits it, and the next step navigates away, which closes it.
 */

import type { TourDefinition } from '../../engine/types';

export const accessTour: TourDefinition = {
  id: 'access',
  version: 1,
  category: 'setup',
  minutes: 3,
  audience: ({ can }) => can('read', 'User'),
  section: /^\/settings\/(users|teams|permissions)(\/|$)/,
  offerOnFirstVisit: true,
  helpChapter: '21-users-teams-permissions',
  steps: [
    {
      id: 'users',
      route: '/settings/users',
      target: 'page-header',
      placement: 'bottom',
    },
    {
      id: 'invite',
      route: '/settings/users',
      target: 'users-invite',
      placement: 'bottom',
      interactive: true,
      optional: true,
      advanceOn: { type: 'element', anchor: 'users-invite-form' },
      audience: ({ can }) => can('invite', 'User'),
    },
    {
      id: 'invite-form',
      target: 'users-invite-form',
      placement: 'left',
      optional: true,
      audience: ({ can }) => can('invite', 'User'),
    },
    {
      id: 'teams',
      route: '/settings/teams',
      target: 'page-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'Team'),
    },
    {
      id: 'permission-sets',
      route: '/settings/permissions',
      target: 'permissions-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'Permission'),
    },
    {
      id: 'compare',
      route: '/settings/permissions',
      target: 'permissions-compare',
      placement: 'bottom',
      interactive: true,
      optional: true,
      advanceOn: { type: 'click' },
      audience: ({ can }) => can('read', 'Permission'),
    },
    {
      id: 'activity',
      route: '/settings/activity',
      target: 'audit-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('view_audit', 'AuditLog'),
    },
    { id: 'done' },
  ],
};
