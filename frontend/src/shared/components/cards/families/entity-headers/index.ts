/**
 * Entity Header Registry
 *
 * Maps entityTypeId → HeaderComponent with getHeaderComponent() lookup.
 *
 * Requirements: 7.2, 7.3
 */

import type { EntityCardHeaderProps } from '../entity-types';
import { PersonHeader } from './PersonHeader';
import { OrganizationHeader } from './OrganizationHeader';
import { LocationHeader } from './LocationHeader';
import { InterviewHeader } from './InterviewHeader';
import { StoryHeader } from './StoryHeader';
import { DefaultHeader } from './DefaultHeader';

/** Registry mapping entityTypeId to header component.
 *
 * A presentation enhancement keyed on an OPEN slug space, not a declaration of
 * which entity types exist. The platform seeds only `person` and `location`;
 * `organization`, `interview` and `story` now arrive by importing a template,
 * and `script` is a tenant convention. Entries for types a given deployment has
 * not imported are simply never looked up — so do not prune this to match the
 * seeded catalog, or importing one of those types would silently lose its
 * header. Anything unregistered gets `DefaultHeader`.
 */
const HEADER_REGISTRY: Record<string, React.ComponentType<EntityCardHeaderProps>> = {
  person: PersonHeader,
  organization: OrganizationHeader,
  location: LocationHeader,
  interview: InterviewHeader,
  story: StoryHeader,
  script: StoryHeader,
};

/**
 * Returns the header component for a given entity type ID.
 * Falls back to DefaultHeader for unregistered types.
 */
export function getHeaderComponent(
  entityTypeId: string
): React.ComponentType<EntityCardHeaderProps> {
  // Own-property check only: `in` would match inherited Object.prototype
  // members (e.g. "constructor", "toString") and return the wrong component.
  // Use hasOwnProperty.call (not Object.hasOwn) to stay within the project's
  // pre-ES2022 tsconfig lib target.
  if (Object.prototype.hasOwnProperty.call(HEADER_REGISTRY, entityTypeId)) {
    return HEADER_REGISTRY[entityTypeId];
  }
  return DefaultHeader;
}

/** List of all registered entity type IDs */
export const REGISTERED_ENTITY_TYPES = Object.keys(HEADER_REGISTRY);

export { PersonHeader } from './PersonHeader';
export { OrganizationHeader } from './OrganizationHeader';
export { LocationHeader } from './LocationHeader';
export { InterviewHeader } from './InterviewHeader';
export { StoryHeader } from './StoryHeader';
export { DefaultHeader } from './DefaultHeader';
