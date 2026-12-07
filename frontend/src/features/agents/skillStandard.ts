/**
 * Skills on the Agent Skills standard (agentskills.io).
 *
 * The name rules match the API's, so the form can say what is wrong before a
 * request is made. An import is a SKILL.md plus text files under references/;
 * anything else in a skill folder (scripts/, assets/) is not accepted, because a
 * Media Lake skill is behaviour only.
 */

export const SKILL_NAME_MAX = 64;
export const SKILL_DESCRIPTION_MAX = 1024;

const NAME = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const REFERENCE = /^references\/[a-z0-9][a-z0-9._-]*[.](md|txt)$/;

export function isSkillName(name: string): boolean {
  return name.length > 0 && name.length <= SKILL_NAME_MAX && NAME.test(name);
}

/** A free-text title as a skill name: "Asset Triage" -> "asset-triage". */
export function skillNameFrom(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, SKILL_NAME_MAX)
    .replace(/-+$/g, '');
}

export interface SkillFile {
  /** The path inside the chosen folder, for example asset-triage/SKILL.md. */
  path: string;
  content: string;
}

export interface SkillReference {
  path: string;
  content: string;
}

/**
 * The SKILL.md and its references from a chosen folder or files. Paths are taken
 * relative to the folder that holds SKILL.md, so `skill/references/a.md` becomes
 * `references/a.md`, and a loose `a.md` picked beside SKILL.md (a file picker
 * gives no folder) becomes `references/a.md` too; files that are not a reference
 * are listed as refused.
 */
export function splitSkillFiles(files: SkillFile[]): {
  skillMd: string | null;
  references: SkillReference[];
  refused: string[];
} {
  const main = files.find((f) => f.path.split('/').pop() === 'SKILL.md');
  if (!main) return { skillMd: null, references: [], refused: files.map((f) => f.path) };
  const root = main.path.slice(0, main.path.length - 'SKILL.md'.length);
  const references: SkillReference[] = [];
  const refused: string[] = [];
  for (const file of files) {
    if (file === main) continue;
    const relative = file.path.startsWith(root) ? file.path.slice(root.length) : file.path;
    // A file picker gives bare names: a loose text file beside SKILL.md is a reference.
    const asReference = relative.includes('/') ? relative : `references/${relative}`;
    if (REFERENCE.test(asReference)) references.push({ path: asReference, content: file.content });
    else refused.push(file.path);
  }
  references.sort((a, b) => a.path.localeCompare(b.path));
  return { skillMd: main.content, references, refused };
}

/** The requested tools an agent does not have, in the order the skill asks for them. */
export function missingTools(requested: string[], have: string[]): string[] {
  const owned = new Set(have);
  return requested.filter((tool) => !owned.has(tool));
}

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

/** Read browser File objects as SkillFiles (folder uploads keep their relative path). */
export async function readSkillFiles(list: FileList | File[]): Promise<SkillFile[]> {
  return Promise.all(
    Array.from(list).map(async (file) => ({
      path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
      content: await readText(file),
    }))
  );
}
