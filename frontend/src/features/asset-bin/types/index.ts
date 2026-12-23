/**
 * Asset Bin Feature - Type Definitions
 *
 * Browser-local asset bin (per user profile, localStorage only).
 * Pipeline trigger form + run-group launch/live-counts types.
 * The bin holds platform references (assets AND asset segments).
 */

import type { FrameRate } from '@/shared/utils/timecode';
import type { Provenance, Ref } from '@/shared/types/ref';

/** The compact asset-type vocabulary the bin renders icons for. */
export type BinAssetType = 'image' | 'video' | 'audio' | 'document' | 'other';

/**
 * What the bin shows for an item — a CACHE of the owning asset's display fields taken
 * when the item was added. Never identity, never shared across principals (the store
 * is scoped per user + tenant), and never shown for a `denied` resolution.
 */
export interface BinItemDisplay {
  /** Owning asset's display name. */
  name: string;
  /** Owning asset's compact type (drives the icon and type-eligibility). */
  type: BinAssetType;
  thumbnail?: string;
  size?: string;
  /** Originating lane for an asset segment lifted from a row (`audio.speaker-turns`). */
  lane?: string;
  /** Frame rate of the owning asset when known, so segment timecodes read in frames. */
  frameRate?: FrameRate;
  /** An entity item's entity type (`person`, `location`) — its row line and eligibility. */
  entityType?: string;
}

/**
 * One item in the bin: a platform reference plus provenance and a
 * display cache. Keyed by `refKey`, so a whole asset and a segment of it are two items,
 * and the same segment added twice is one.
 */
export interface BinItem {
  ref: Ref;
  refKey: string;
  provenance?: Provenance[];
  addedAt: number;
  display: BinItemDisplay;
}

/** What a caller hands the store: the key and timestamp are derived. */
export type BinItemInput = Omit<BinItem, 'addedAt' | 'refKey'>;

/**
 * Favorite collection for quick-add functionality
 */
export interface FavoriteCollection {
  id: string;
  name: string;
  color?: string;
}

/**
 * Favorite workflow for quick-execute functionality
 */
export interface FavoriteWorkflow {
  id: string;
  name: string;
  icon?: string;
}

// Run-group / trigger-form types

/** Trigger form field types supported by the generated form. */
export type TriggerFormFieldType =
  'text' | 'select' | 'multiselect' | 'number' | 'json' | 'textarea' | 'boolean';

/** A single field of a pipeline's trigger-form declaration. */
export interface TriggerFormField {
  name: string;
  type: TriggerFormFieldType;
  label: string;
  required: boolean;
  /** Pre-fill. The declaration (``domain/trigger_form.py``) spells it ``default``; the
   *  camelCase spelling is kept for callers that build fields by hand. */
  default?: unknown;
  defaultValue?: unknown;
  options?: { value: string; label: string }[];
  description?: string;
}

/** One pipeline entry from POST pipelines/runnable. */
export interface RunnablePipeline {
  pipelineId: string;
  name: string;
  description?: string;
  /** Environment this eligibility was resolved for. */
  environmentId: string;
  /** Frozen alias-resolved version. */
  pipelineVersionId: string;
  /** Asset types the trigger accepts (`["any"]` when unrestricted). */
  accepts: string[];
  /** Reference kinds the trigger accepts (default asset + entity; `asset_segment` opt-in). */
  subjectKinds: string[];
  /** Canonical ref keys of the requested subjects this pipeline runs on. */
  compatibleSubjectKeys: string[];
  /** M — number of requested subjects. */
  totalSubjects: number;
  triggerForm: TriggerFormField[];
  /**
   * The pipeline holds a step that changes collections. A run you start acts
   * as you there, so it can change any collection you can.
   */
  changesCollections?: boolean;
}

/** Response data of POST pipelines/runnable. */
export interface RunnablePipelinesResponse {
  environments: string[];
  pipelines: RunnablePipeline[];
}

/** Per-subject start status inside a run group. */
export type RunGroupSubjectStatus = 'pending' | 'started' | 'failed_start';

/** One subject's manifest entry: the ref whole, its key, and its start state. */
export interface RunGroupSubject {
  ref: Ref;
  refKey: string;
  assetType?: string;
  status: RunGroupSubjectStatus;
  executionId?: string;
  errorClass?: string;
}

/**
 * A launch subject as the API takes it: a flattened `SubjectInput` plus the owning
 * asset's type for eligibility. `provenance` rides along; `assetType` is display only.
 */
export type LaunchSubject = Ref & {
  provenance?: Provenance[];
  assetType?: string;
  /** An entity subject's entity type, for type-eligibility. Display only. */
  entityType?: string;
};

/** Response data of POST pipelines/run-groups (201). */
export interface CreateRunGroupResponse {
  runGroupId: string;
  pipelineId: string;
  pipelineName: string;
  pipelineVersionId: string;
  environmentId: string;
  subjects: RunGroupSubject[];
  createdBy: string;
  createdAt: string;
  totalSubjects: number;
}

/** Response data of GET pipelines/run-groups/{runGroupId}. */
export interface RunGroupDetail {
  runGroupId: string;
  pipelineId: string;
  pipelineName: string;
  environmentId: string;
  totalSubjects: number;
  subjects: RunGroupSubject[];
  counts: {
    pending: number;
    started: number;
    failedStart: number;
  };
  executionCounts: {
    running: number;
    succeeded: number;
    failed: number;
    timedOut: number;
    aborted: number;
    cached: number;
  };
}

/** Response data of POST pipelines/run-groups/{id}/retry-failed. */
export interface RetryFailedStartsResponse {
  runGroupId: string;
  retriedSubjectKeys: string[];
}

/** Body of POST pipelines/run-groups. */
export interface CreateRunGroupInput {
  pipelineId: string;
  environmentId: string;
  subjects: LaunchSubject[];
  triggerFormValues: Record<string, unknown>;
}

/** Minimal reference to the most recently launched run group (view state). */
export interface ActiveRunGroup {
  runGroupId: string;
  pipelineId: string;
  pipelineName: string;
  totalSubjects: number;
  /** When the user launched it (epoch ms). Orders the Activity side's run list. */
  startedAt?: number;
}

/** How many run groups the Activity side loads per page (the server list's default). */
export const RUN_GROUP_PAGE_SIZE = 10;

/** One row of `GET pipelines/run-groups`: the caller's own run groups, newest first. */
export interface RunGroupListItem {
  runGroupId: string;
  pipelineId: string;
  pipelineName: string;
  totalSubjects: number;
  /** ISO 8601. */
  createdAt: string;
  /** `open` while members are still running; then the batch's final state. */
  batchState: string;
  terminalCount: number;
  settledAt: string | null;
}

export interface RunGroupListPage {
  items: RunGroupListItem[];
  nextCursor: string | null;
}

// Store types

/** Persisted, per-user-and-tenant slice of the bin. */
export interface AssetBinProfileState {
  items: BinItem[];
  favoriteCollections: FavoriteCollection[];
}

/**
 * Asset bin state
 */
export interface AssetBinState {
  /** Items currently in the bin (active profile working copy). */
  items: BinItem[];
  /** Whether the bin panel is open */
  isOpen: boolean;
  /** Current bin panel width in px (view state — lets the layout reserve space). */
  panelWidth: number;
  /** User's favorite collections for quick access (active profile) */
  favoriteCollections: FavoriteCollection[];
  /** Per-identity persisted slices, keyed by authenticated user and tenant. */
  profiles: Record<string, AssetBinProfileState>;
  /** Active authenticated user-and-tenant scope (null until identity handoff). */
  activeProfileId: string | null;
  /** Most recently launched run group (view state). The run list is the server's. */
  activeRunGroup: ActiveRunGroup | null;
  /** Which side of the panel is showing: the bin's items, or the user's jobs. View state. */
  view: AssetBinView;
  /** The job the Activity side should scroll to and ring (from a notification link). */
  activityFocusId: string | null;
}

/** The bin panel's two sides. `activity` lists jobs the user started (downloads today). */
export type AssetBinView = 'bin' | 'activity';

/**
 * Asset bin store actions
 */
export interface AssetBinActions {
  /** Add one item (asset or asset segment); a duplicate key is a no-op. */
  addItem: (item: BinItemInput) => void;
  /** Add several items, skipping keys already present. */
  addItems: (items: BinItemInput[]) => void;
  /** Remove one item by its canonical ref key. */
  removeItem: (refKey: string) => void;
  /** Remove several items by key. */
  removeItems: (refKeys: string[]) => void;
  /** Clear all items from the bin */
  clearBin: () => void;
  /** Whether an item with this key is in the bin */
  isInBin: (refKey: string) => boolean;
  /** Toggle an item in/out of the bin */
  toggleItem: (item: BinItemInput) => void;
  /** Open the bin panel */
  openBin: () => void;
  /** Close the bin panel */
  closeBin: () => void;
  /** Toggle the bin panel */
  toggleBin: () => void;
  /** Record the panel's current width (resize sync for the layout). */
  setPanelWidth: (width: number) => void;
  /** Flip the panel between the bin and Activity (does not open or close it). */
  setView: (view: AssetBinView) => void;
  /** Open the panel on Activity, optionally ringing one job. */
  showActivity: (focusId?: string | null) => void;
  /** Add a collection to favorites */
  addFavoriteCollection: (collection: FavoriteCollection) => void;
  /** Remove a collection from favorites */
  removeFavoriteCollection: (collectionId: string) => void;
  /** Hand off the authenticated identity; both user and non-empty tenant are required. */
  setProfileId: (userId: string | null, tenantId: string | null) => void;
  /** Record the most recently launched run group (view state). */
  setActiveRunGroup: (runGroup: ActiveRunGroup) => void;
  /** Clear the active run group reference. */
  clearActiveRunGroup: () => void;
}
