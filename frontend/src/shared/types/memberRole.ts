/**
 * A member's role in a tenant: their baseline access. Teams and direct grants
 * add to it. `none` means teams and direct grants only. Mirrors the backend
 * `MemberRole` (shared_utilities.membership_types).
 */
export type MemberRole = 'none' | 'viewer' | 'editor' | 'admin';

/** Picker order, most common first; `none` last. */
export const MEMBER_ROLES: readonly MemberRole[] = ['viewer', 'editor', 'admin', 'none'];

/** The settings i18n key for a role's label (`TENANTS.ROLE_*`). */
export const memberRoleLabelKey = (role: MemberRole): string =>
  `TENANTS.ROLE_${role.toUpperCase()}`;
