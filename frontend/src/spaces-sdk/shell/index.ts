/**
 * `@medialake/spaces-sdk/shell` -- the top-bar centre slot, the Space's own identity and
 * navigation, its strings and its stored preferences.
 *
 * `useSpaceTitle(title)` names the Space's row in the user's recent sessions.
 * `openIn(spaceId, resource)` hands a resource to another Space through the shell's resolver.
 * Version 0.x: no stability promise yet.
 */
export { useSpace } from '@/features/spaces/context';
export type { SpaceContextValue } from '@/features/spaces/context';
export { useSpaceT } from '@/features/spaces/useSpaceT';
export { TopBarSlot } from '@/shared/components/ui/primitives';
export { useSpacePreference, useSpacePreferences } from './preferences';
export { useSpaceTitle } from './title';
export { openIn } from '@/features/spaces/openIn';
export type { ResourceKind, ResourceRef } from '@/features/spaces/resource';
