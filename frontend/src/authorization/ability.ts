/**
 * CASL Ability Factory and Context
 *
 * Creates and manages CASL abilities based on user context.
 *
 * ## Invariant: this mirror is AFFORDANCE-ONLY, never the enforcement boundary
 *
 * The ability built here is a **client-side mirror** of the server's
 * authorization decision, derived from the SAME access-token scopes
 * (`custom:permissions`) and the SAME platform carve-out the server enforces
 * (`backend/src/auth/custom_authorizer/permissions.py`, `permission_granted`,
 * pinned to `SCHEMA_VERSION = 1`). Its ONLY job is affordance: show/enable the
 * actions the server would permit and hide/disable the rest, so a user is not
 * offered actions that would just be rejected.
 *
 * It is NEVER the enforcement point:
 *  - The `api` client (`@/shared/api`, ky) always carries the access token to
 *    API Gateway, where the Custom Authorizer is the sole,
 *    authoritative decision point.
 *  - Removing, bypassing, or staling any gate in this module changes ONLY the
 *    UI affordance — it never grants access. The server stays fail-closed.
 *
 * Consequently the mirror must never OVER-grant relative to the backend
 * matcher; that one-way contract is locked by `__tests__/backendParity.test.ts`
 * (a TS oracle port of `permission_granted`). A backend `SCHEMA_VERSION` bump
 * requires re-checking that oracle. See `authorization/README.md`.
 */

import {
  createMongoAbility,
  ForbiddenError,
  AbilityBuilder,
  type MongoAbility,
  type SubjectType,
} from '@casl/ability';
import { createContext } from 'react';
import { createContextualCan } from '@casl/react';
import type { Action, Subject } from './constants';
import type { AppAbility, MediaLakeUser, PermissionCheckResult, AnySubjectInstance } from './types';
import { defineAllRules } from './rules';
import { intersectScopes } from './utils/spaceAccess';

/**
 * Detects the subject type from an object or string.
 * Used by CASL to match conditions against instances.
 *
 * @param subject - The subject to detect type from
 * @returns The subject type string
 */
export function detectSubjectType(
  subject: AnySubjectInstance | Subject | { __typename?: string }
): SubjectType {
  // String subjects are returned directly
  if (typeof subject === 'string') {
    return subject;
  }

  // Objects with __typename use that value
  if (subject && typeof subject === 'object' && '__typename' in subject) {
    return subject.__typename as SubjectType;
  }

  // Fallback to constructor name for class instances
  if (subject && typeof subject === 'object' && subject.constructor) {
    return subject.constructor.name as SubjectType;
  }

  return 'unknown';
}

/**
 * Creates an empty ability with no permissions.
 * Used for unauthenticated users or users without tenant context.
 *
 * @returns Empty CASL ability
 */
export function createEmptyAbility(): AppAbility {
  return createMongoAbility<[Action, Subject]>([], {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- CASL library requires this cast for detectSubjectType
    detectSubjectType: detectSubjectType as any,
  }) as AppAbility;
}

/**
 * Creates a CASL ability based on user context.
 *
 * @param user - The user to create ability for (null for unauthenticated)
 * @param spaceScopes - Inside a Space: the scopes its manifest declares. An action is then
 *   allowed only when the user's claims AND at least one of these scopes grant it (each side
 *   matched with the server's matcher; both may hold wildcards). Omitted outside a Space.
 * @returns Configured CASL ability
 */
export function createAbilityFor(
  user: MediaLakeUser | null,
  spaceScopes?: readonly string[]
): AppAbility {
  // Return empty ability for null user
  if (!user) {
    return createEmptyAbility();
  }

  // Return empty ability for user without tenantId
  if (!user.tenantId) {
    return createEmptyAbility();
  }

  // Create ability builder
  const builder = new AbilityBuilder<AppAbility>(createMongoAbility);

  // Inside a Space the claims are narrowed to what the Space's manifest also grants.
  const effectiveUser =
    spaceScopes === undefined
      ? user
      : { ...user, scopes: intersectScopes(user.scopes ?? [], spaceScopes) };

  // Define rules based on user context
  defineAllRules(builder, effectiveUser);

  return builder.build({
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    detectSubjectType: detectSubjectType as any,
  }) as AppAbility;
}

/**
 * Updates an existing ability with new rules based on user context.
 * Used for reactive updates when user changes.
 *
 * @param ability - The ability to update
 * @param user - The new user context (null to clear)
 */
export function updateAbility(ability: MongoAbility, user: MediaLakeUser | null): void {
  if (!user || !user.tenantId) {
    // Clear all rules for null user or missing tenant
    ability.update([]);
    return;
  }

  // Rebuild rules for the new user using builder
  const builder = new AbilityBuilder<AppAbility>(createMongoAbility);
  defineAllRules(builder, user);

  // Update the original ability with new rules
  ability.update(builder.rules);
}

/**
 * React context for the CASL ability.
 * Default value is an empty ability.
 */
export const AbilityContext = createContext<AppAbility>(createEmptyAbility());

/**
 * CASL Can component bound to AbilityContext.
 * Use for declarative permission checks in JSX.
 *
 * @example
 * <Can I="read" a="Asset">
 *   <AssetList />
 * </Can>
 */
export const Can = createContextualCan(AbilityContext.Consumer);

/**
 * Custom error class for permission denials.
 * Extends Error with additional context about the denial.
 */
export class PermissionDeniedError extends Error {
  /** The action that was denied */
  readonly action: Action;
  /** The subject the action was attempted on */
  readonly subject: Subject;
  /** The field that was denied (if field-level) */
  readonly field?: string;
  /** The user who was denied */
  readonly user?: MediaLakeUser;

  constructor(
    action: Action,
    subject: Subject,
    options?: { field?: string; user?: MediaLakeUser; message?: string }
  ) {
    const message =
      options?.message ||
      `Permission denied: cannot ${action} ${subject}${options?.field ? `.${options.field}` : ''}`;
    super(message);
    this.name = 'PermissionDeniedError';
    this.action = action;
    this.subject = subject;
    this.field = options?.field;
    this.user = options?.user;
  }
}

/**
 * Throws a ForbiddenError if the ability does not allow the action.
 * Use for imperative permission checks that should throw on denial.
 *
 * @param ability - The ability to check
 * @param action - The action to check
 * @param subject - The subject to check against
 * @param field - Optional field for field-level checks
 * @throws ForbiddenError if permission is denied
 */
export function throwUnlessCan(
  ability: AppAbility,
  action: Action,
  subject: Subject | AnySubjectInstance,
  field?: string
): void {
  ForbiddenError.from(ability).throwUnlessCan(action, subject as Subject, field);
}

/**
 * Checks permission and returns a result object.
 * Use for permission checks that need the reason for denial.
 *
 * @param ability - The ability to check
 * @param action - The action to check
 * @param subject - The subject to check against
 * @param field - Optional field for field-level checks
 * @returns Permission check result with allowed flag and optional reason
 */
export function checkPermission(
  ability: AppAbility,
  action: Action,
  subject: Subject | AnySubjectInstance,
  field?: string
): PermissionCheckResult {
  const allowed = field
    ? ability.can(action, subject as Subject, field)
    : ability.can(action, subject as Subject);

  if (allowed) {
    return { allowed: true };
  }

  // Try to get the reason from CASL
  const rule = ability.relevantRuleFor(action, subject as Subject, field);
  const reason = rule?.reason;

  return {
    allowed: false,
    reason:
      reason || `Cannot ${action} ${typeof subject === 'string' ? subject : subject.__typename}`,
  };
}
