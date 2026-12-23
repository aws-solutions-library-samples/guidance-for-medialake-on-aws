/** Types for sync-spaces.mjs, imported by its tests and the vitest global setup. */
export declare const SUPPORTED_KEYWORDS: ReadonlySet<string>;
export declare function validateSchema(
  value: unknown,
  schema: Record<string, unknown>,
  root?: Record<string, unknown>,
  path?: string
): string[];
export declare function syncSpaces(opts: {
  repoRoot: string;
  frontendDir: string;
  excludeExamples?: boolean;
  customerRoots?: string[];
}): { status: 'no-extensions' | 'synced'; spaces: string[]; warnings: string[] };
export declare function readFirstParty(file: string): { ids: Set<string>; warning: string | null };
export declare function localeProblems(dir: string): string[];
export declare function spaceSourceDirs(
  root: string
): { id: string; version: string; dir: string }[];
export declare function flattenKeys(obj: Record<string, unknown>, prefix?: string): string[];
export declare function stageDirs(frontendDir: string, pid: number): { stage: string; old: string };
export declare function moveDir(
  from: string,
  to: string,
  rename?: (from: string, to: string) => void
): void;
export declare const SCRIPT_EXTENSIONS: readonly string[];
export declare const NON_CODE_EXTENSIONS: readonly string[];
export declare function customerFileProblems(
  files: string[],
  readText?: (file: string) => string
): string[];
export declare function scriptProblems(file: string, text: string): string[];
