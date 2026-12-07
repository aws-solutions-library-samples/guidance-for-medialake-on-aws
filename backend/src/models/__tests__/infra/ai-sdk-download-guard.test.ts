/**
 * Guard: every AI SDK generation call in service code routes media downloads through
 * `safeAiSdkDownload`. Without `experimental_download`, the SDK's default downloader
 * fetches caller-supplied URLs in this Lambda with no address checks and a 2 GiB cap.
 *
 */

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = join(__dirname, '..', '..');
const SKIP = new Set(['node_modules', '__tests__', 'dist', 'build', 'cdk.out']);
const CALL = /\b(generateText|generateObject|streamText|streamObject)\(\{/g;

function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
        if (SKIP.has(name)) return [];
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return sourceFiles(path);
        return name.endsWith('.ts') && !name.endsWith('.d.ts') ? [path] : [];
    });
}

/** Text of the object literal that opens at `start` (the `{`). */
function objectLiteralAt(src: string, start: number): string {
    let depth = 0;
    for (let i = start; i < src.length; i++) {
        if (src[i] === '{') depth++;
        else if (src[i] === '}' && --depth === 0) return src.slice(start, i + 1);
    }
    return src.slice(start);
}

describe('AI SDK media download guard', () => {
    it('finds the generation calls it guards', () => {
        const count = sourceFiles(ROOT).reduce((n, f) => n + [...readFileSync(f, 'utf8').matchAll(CALL)].length, 0);
        expect(count).toBeGreaterThanOrEqual(7);
    });

    it('every generateText/generateObject/streamText call passes experimental_download: safeAiSdkDownload', () => {
        const offenders: string[] = [];
        for (const file of sourceFiles(ROOT)) {
            const src = readFileSync(file, 'utf8');
            for (const match of src.matchAll(CALL)) {
                const args = objectLiteralAt(src, match.index! + match[0].length - 1);
                if (!/experimental_download:\s*safeAiSdkDownload\b/.test(args)) {
                    const line = src.slice(0, match.index).split('\n').length;
                    offenders.push(`${relative(ROOT, file)}:${line}`);
                }
            }
        }
        expect(offenders).toEqual([]);
    });
});
