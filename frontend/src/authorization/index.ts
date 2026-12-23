/**
 * Authorization Module — the affordance-parity framework
 *
 * Centralized authorization abstraction layer using CASL for attribute-based
 * access control. This is the **single shared way** to gate a console surface.
 *
 * ⚠️ **Affordance-only invariant:** this mirror derives from the same
 * access-token scopes + platform carve-out the server enforces and is NEVER the
 * enforcement boundary — removing a gate changes only the UI, never access. The
 * Custom Authorizer is authoritative. See `./README.md` and
 * the docstring in `./ability.ts`; the contract is locked by
 * `./__tests__/backendParity.test.ts` and `./__tests__/gatingGuardrail.test.ts`.
 *
 * ## Gating surface (which primitive when)
 * - **Hide:** `<PermissionGate action subject>`
 * - **Disable (stay visible):** `<PermissionGate ... passThrough>{(allowed)=>…}`
 * - **Route/section guard:** `<RequirePermission action subject>`
 * - **Imperative:** `usePermission().can / cannot / hasScope`
 * - **Declarative:** `<Can I="…" a="…">`
 * - **Domain hooks:** `useAssetPermissions` / `useCollectionPermissions` / …
 *
 * @example
 * // Setup in App.tsx
 * import { PermissionProvider } from '@/authorization';
 *
 * <PermissionProvider user={currentUser}>
 *   <App />
 * </PermissionProvider>
 *
 * @example
 * // Using hooks
 * import { usePermission, useAssetPermissions } from '@/authorization';
 *
 * const { can } = usePermission();
 * const { canUpdateThis } = useAssetPermissions();
 *
 * @example
 * // Using components
 * import { PermissionGate, RequirePermission } from '@/authorization';
 *
 * <PermissionGate action="update" subject="Asset">
 *   <EditButton />
 * </PermissionGate>
 */

// Constants
export {
  Actions,
  Subjects,
  PLATFORM_PLANE_SUBJECTS,
  Roles,
  RoleHierarchy,
  AssetStatus,
  WorkflowStatus,
  CollectionAccessLevel,
  COLLECTION_LEVELS_ALLOWED,
  PermissionErrorKeys,
  ActionTranslationKeys,
  SubjectTranslationKeys,
  RoleTranslationKeys,
} from './constants';

// Types
export type {
  Action,
  Subject,
  Role,
  AssetStatusType,
  WorkflowStatusType,
  CollectionAccessLevelType,
} from './constants';

export type {
  MediaLakeUser,
  SubjectInstance,
  AssetInstance,
  CollectionInstance,
  WorkflowInstance,
  UserInstance,
  AnySubjectInstance,
  AppAbility,
  PermissionCheckResult,
  UsePermissionReturn,
  UseDomainPermissionsReturn,
  UseAssetPermissionsReturn,
  UseCollectionPermissionsReturn,
  UseWorkflowPermissionsReturn,
  PermissionProviderProps,
  PermissionGateProps,
  RequirePermissionProps,
  MultiPermissionGateProps,
  OwnerOnlyProps,
} from './types';

// Ability factory and utilities
export {
  createAbilityFor,
  createEmptyAbility,
  updateAbility,
  detectSubjectType,
  AbilityContext,
  Can,
  PermissionDeniedError,
  throwUnlessCan,
  checkPermission,
} from './ability';

// Hooks
export {
  usePermission,
  useAssetPermissions,
  useStorageTieringPermissions,
  useCollectionPermissions,
  useWorkflowPermissions,
  useTeamPermissions,
  useEntityFacePermissions,
  useSchemaPermissions,
  useAuthorizationI18n,
  UserContext,
} from './hooks';

export type {
  UseAuthorizationI18nReturn,
  UseEntityFacePermissionsReturn,
  UseSchemaPermissionsReturn,
} from './hooks';

// Mapper
export { mapAuthUserToMediaLakeUser } from './mappers/mapAuthUser';

// Components
export {
  PermissionBridge,
  PermissionProvider,
  PermissionGate,
  RequirePermission,
  MultiPermissionGate,
  OwnerOnly,
  withRequirePermission,
} from './components';

// Utilities
export { checkRoutePermission } from './utils/checkRoutePermission';
export { canOpenSpace, intersectScopes, isValidSpaceId } from './utils/spaceAccess';
export {
  toAssetInstance,
  toCollectionInstance,
  toWorkflowInstance,
  toUserInstance,
} from './utils/instanceBuilders';

// Rules (exported for testing)
export {
  defineAllRules,
  definePermissionSetRules,
  defineAssetRestrictions,
  defineCollectionRestrictions,
  defineWorkflowRestrictions,
  defineUserRestrictions,
  definePipelineRestrictions,
} from './rules';
