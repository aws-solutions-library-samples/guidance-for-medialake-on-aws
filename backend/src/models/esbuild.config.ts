import { build, type Plugin } from 'esbuild';
import { readdirSync, existsSync, readFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

/**
 * esbuild configuration for the models service.
 *
 * - Bundles all dependencies including @aws-sdk/* for version consistency
 * - Externalizes @aws-lambda-powertools/* (provided as managed Lambda Layer)
 * - Targets node24 with ESM format and linked source maps
 * - Enables minification and tree-shaking
 * - Includes CommonJS require shim banner for ESM compatibility
 */

const entryPoints: string[] = [];

// API handler entry point
if (existsSync('api/index.ts')) {
    entryPoints.push('api/index.ts');
}

// Worker handler entry points (workers/{name}/index.ts)
const workersDir = 'workers';
if (existsSync(workersDir)) {
    for (const dir of readdirSync(workersDir, { withFileTypes: true })) {
        if (dir.isDirectory()) {
            const workerEntry = join(workersDir, dir.name, 'index.ts');
            if (existsSync(workerEntry)) {
                entryPoints.push(workerEntry);
            }
        }
    }
}

/**
 * Bundle `undici` into the AI SDK's media download path.
 *
 * AI SDK 7 fetches a media URL (an image or file part) through a hardened fetch that
 * pins DNS and refuses private addresses, and it loads `undici` for that with
 * `module.createRequire(getCurrentModulePath())("undici")`. esbuild cannot follow a
 * require built at runtime, so the Lambda bundle shipped without `undici` and every
 * media URL failed with "Cannot find module 'undici'". Rewriting that one call to a
 * static `require("undici")` lets esbuild bundle it and keeps the SDK's protections.
 *
 * provider-utils 5.0.81 (AI SDK 7.0.17x) no longer loads `undici` at all, so there is
 * nothing to rewrite and the file passes through. That is not a loss of protection
 * here: every generation call passes `experimental_download: safeAiSdkDownload`
 * (`infra/ai-sdk-download.ts`), so media URLs go through this service's own safe fetch,
 * not the SDK's. The build still fails if the file loads `undici` some OTHER way, and
 * the check after the build fails on any package loaded through `createRequire`.
 */
const DYNAMIC_UNDICI = 'module.createRequire(getCurrentModulePath())("undici")';
const bundleUndici: Plugin = {
    name: 'bundle-undici',
    setup(pluginBuild) {
        pluginBuild.onLoad(
            { filter: /[\\/]@ai-sdk[\\/]provider-utils[\\/]dist[\\/]index\.js$/ },
            async (args) => {
                const source = await readFile(args.path, 'utf8');
                if (source.includes(DYNAMIC_UNDICI)) {
                    return {
                        contents: source.replace(DYNAMIC_UNDICI, 'require("undici")'),
                        loader: 'js',
                    };
                }
                if (/["']undici["']/.test(source)) {
                    throw new Error(
                        `${args.path} loads undici without ${DYNAMIC_UNDICI}; ` +
                            'review how it loads undici before changing this plugin',
                    );
                }
                return undefined;
            },
        );
    },
};

await build({
    entryPoints,
    bundle: true,
    platform: 'node',
    target: 'node24',
    format: 'cjs',
    sourcemap: 'linked',
    minify: true,
    treeShaking: true,
    outdir: 'dist',
    external: [
        '@aws-lambda-powertools/*',
    ],
    plugins: [bundleUndici],
});

// Nothing else may load a package at runtime: such a package is not in the bundle.
for (const file of readdirSync('dist', { recursive: true, encoding: 'utf8' })) {
    if (!file.endsWith('.js')) continue;
    const output = readFileSync(join('dist', file), 'utf8');
    if (/createRequire\([^)]*\)\(\s*["'][^"'.\/][^"']*["']\s*\)/.test(output)) {
        throw new Error(`dist/${file} loads a package through createRequire at runtime`);
    }
}
