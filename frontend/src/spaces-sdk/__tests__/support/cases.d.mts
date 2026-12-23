/** Types for cases.mjs, imported by the customer boundary test. */
export interface BoundaryCase {
  /** File written into the Space, relative to its version folder. */
  file: string;
  /** What `src/index.tsx` imports. */
  spec: string;
  content?: string;
  /** Extra files written next to it. */
  extra?: Record<string, string>;
  /** Which control must stop it: the sync step, the lint rule, or nothing (it stays inside). */
  by: 'sync' | 'scan' | 'lint' | 'inside';
  /** Without the refusal, the bundle would hold application code. */
  leaks?: boolean;
}
export declare const MARKER: string;
export declare const LEAK: string;
export declare const CASES: BoundaryCase[];
