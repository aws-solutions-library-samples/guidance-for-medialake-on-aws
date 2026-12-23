// Finds OpenWiki's claims store module from the `openwiki` program that is actually run.
//
// `npm root -g` answers for whichever `npm` is first on PATH, which can belong to a different
// Node install than the `openwiki` binary (two Node installs on one machine). The binary's own
// real path always leads to its own package, so the lookup starts there.

import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { delimiter, dirname, join, resolve } from 'node:path';

export const STORE_MODULE = 'dist/claims/brains/code/store.js';

/** Absolute path of the program `bin` names (a path, or a name looked up on `pathEnv`), or null. */
export function resolveProgram(bin, pathEnv = process.env.PATH || '') {
    if (bin.includes('/')) return existsSync(bin) ? resolve(bin) : null;
    for (const dir of pathEnv.split(delimiter).filter(Boolean)) {
        const candidate = join(dir, bin);
        if (existsSync(candidate)) return candidate;
    }
    return null;
}

/** Walks up from the program's real path to the `openwiki` package root, or null. */
export function packageRootOf(programPath) {
    let dir = dirname(realpathSync(programPath));
    for (;;) {
        const manifest = join(dir, 'package.json');
        if (existsSync(manifest)) {
            try {
                if (JSON.parse(readFileSync(manifest, 'utf8')).name === 'openwiki') return dir;
            } catch {
                // an unreadable manifest is not ours; keep walking
            }
        }
        const parent = dirname(dir);
        if (parent === dir) return null;
        dir = parent;
    }
}

/** `{ path }` of the store module, or `{ reason }` saying why it cannot be found. */
export function locateStoreModule(bin, pathEnv = process.env.PATH || '') {
    const program = resolveProgram(bin, pathEnv);
    if (!program) return { reason: `${bin} was not found on PATH` };
    const root = packageRootOf(program);
    if (!root) return { reason: `${program} does not belong to an openwiki package` };
    const path = join(root, STORE_MODULE);
    if (!existsSync(path)) return { reason: `${path} does not exist (this OpenWiki version moved its claims store)` };
    return { path };
}
