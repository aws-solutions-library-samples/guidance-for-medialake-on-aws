/**
 * Users Service Feature Module
 *
 * Public API for the users management feature at /settings/users.
 */

// Page component
export { UsersPage } from './UsersPage';

// Types
export type {
  UserSummary,
  UserDetail,
  CreateUserInput,
  UpdateUserInput,
  BatchResult,
  AvailableTenant,
  AvailableTeam,
} from './types/users.types';

// API hooks
export {
  useUsers,
  useUsersInfinite,
  USERS_PAGE_SIZE,
  useUser,
  useAvailableTenants,
  useAvailableTeams,
  useCreateUser,
  useUpdateUser,
  useDeleteUser,
  useEnableUser,
  useDisableUser,
  useResetUserPassword,
  useBatchEnableUsers,
  useBatchDisableUsers,
  useBatchDeleteUsers,
  userAdminKeys,
} from './api';
