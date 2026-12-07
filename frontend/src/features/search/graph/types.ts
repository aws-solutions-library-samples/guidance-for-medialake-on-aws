/** The `POST /search/graph` response (backend `domain/graph_executor.py`). */

export type GraphSearchStatus = 'ok' | 'no_results' | 'needs_clarification' | 'no_match';
export type EvidenceKind = 'appearance' | 'speaker' | 'mention';

export interface GraphEntityRef {
  id: string;
  name: string;
  type: string;
}

export interface GraphEntityEntry {
  as: string;
  status: 'resolved' | 'ambiguous' | 'not_found';
  match?: 'exact' | 'partial' | 'close' | 'id';
  entity?: GraphEntityRef;
  candidates?: GraphEntityRef[];
  /** Other records that look like the same entity ("Whitcombe" for "Garrett Whitcombe"). */
  similar?: GraphEntityRef[];
  /** The `similar` ids searched too, when the plan set `includeSimilar`. */
  included?: string[];
  query?: { name?: string; type?: string; ids?: string[] };
}

export interface GraphEvidence {
  as: string;
  entityId: string;
  name?: string;
  kind: EvidenceKind;
  via?: { id: string; name?: string; type?: string };
}

export interface GraphSegment {
  assetId: string;
  assetTitle?: string;
  segmentId?: string;
  lane: string;
  startMs?: number | null;
  endMs?: number | null;
  label?: string;
  evidence: GraphEvidence[];
}

export interface GraphAsset {
  assetId: string;
  title: string;
  assetType?: string;
  thumbnail?: string | null;
  matches: { as: string; entityId: string; name?: string; link: 'direct' | 'related' }[];
}

export interface GraphGroup {
  entity: GraphEntityRef;
  level: 'segment' | 'asset';
  assetCount: number;
  segmentCount: number;
  assets: string[];
  segments: number[];
}

export interface GraphSearchResult {
  status: GraphSearchStatus;
  entities: GraphEntityEntry[];
  groups: GraphGroup[];
  assets: GraphAsset[];
  segments: GraphSegment[];
  totals: { assets: number; segments: number };
  explain: string[];
  truncated: boolean;
  /** Each set's size; a hop set names the entities it reached. */
  sets?: GraphSet[];
  /** What the plan asked for (`assets`, `segments`); absent from older responses. */
  asked?: ('assets' | 'segments')[];
}

export interface GraphSet {
  as: string;
  size: number;
  reachedBy?: { entityId: string; name: string; from: string; relationship: string }[];
}

export interface GraphSearchPlan {
  entities: ({ as: string; type?: string } & (
    | { name: string; includeSimilar?: boolean }
    | { ids: string[] }
  ))[];
  hops?: unknown[];
  assets?: { withAll?: string[]; withAny?: string[] };
  segments?: {
    withAll?: string[];
    withAny?: string[];
    evidence?: EvidenceKind[];
    limit?: number;
  };
  groupBy?: { type: string };
  limit?: number;
}
