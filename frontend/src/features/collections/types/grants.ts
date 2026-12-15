/** Grants wire types (`collections/{id}/grants`, inheritance, owner, move preview). */

import type { CollectionOwner, GrantLevel } from './collection';

export type GranteeKind = 'user' | 'team' | 'tenant';

export interface Grant {
  granteeKind: GranteeKind;
  granteeId: string;
  level: GrantLevel;
  expiresAt: string | null;
  grantedBy: string;
  grantedAt: string;
  /** False once the grant has expired. */
  active: boolean;
}

/** A grant row in the listing, direct or inherited from an ancestor. */
export interface GrantRow extends Grant {
  /** Inherited rows are read-only on the child. */
  inherited: boolean;
  sourceCollectionId: string | null;
  sourceCollectionName: string | null;
}

export interface GrantsListing {
  items: GrantRow[];
  inherit: boolean;
  owner: CollectionOwner;
  /** The tenant setting that allows an "Everyone in this tenant" grant. */
  tenantWideAllowed: boolean;
  grantCount: number;
  limit: number;
  version: number;
}

export interface PutGrantInput {
  level: GrantLevel;
  expiresAt?: string | null;
}

export interface RemovedGrant {
  granteeKind: GranteeKind;
  granteeId: string;
  removed: true;
}

export interface TransferOwnerInput {
  owner: CollectionOwner;
  expectedVersion?: number;
}

export interface ShareableUser {
  id: string;
  name: string;
  email?: string;
}

export interface ShareableTeam {
  id: string;
  name: string;
}

export interface ShareablePrincipals {
  users: ShareableUser[];
  teams: ShareableTeam[];
  truncated: { users: boolean; teams: boolean };
}

export type AccessLevelOrNone = GrantLevel | 'owner' | 'none' | null;

export interface AccessChange {
  kind: GranteeKind;
  id: string;
  name: string | null;
  before: AccessLevelOrNone;
  after: AccessLevelOrNone;
}

/** Who gains and who loses access when a collection moves under another parent. */
export interface MovePreview {
  gained: { count: number; items: AccessChange[] };
  lost: { count: number; items: AccessChange[] };
  tenantWide: { before: boolean; after: boolean } | null;
}
