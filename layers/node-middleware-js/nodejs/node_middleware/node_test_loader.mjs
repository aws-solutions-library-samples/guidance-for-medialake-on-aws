/**
 * Load a node's `handler.ts` directly under `node --test`, without bundling.
 *
 * Node handlers import the layer extensionless (`.../node_middleware/index`),
 * which esbuild resolves at bundle time, and their package.json is
 * `"type": "commonjs"` because the bundle is CJS. Node's own TypeScript support
 * needs neither, so this resolve/load hook adds `.ts` to relative imports that
 * miss and loads `handler.ts` as an ES module. Test-only: nothing deployed uses
 * it.
 */
import { register } from "node:module";
import { pathToFileURL } from "node:url";

const HOOKS = `
export async function resolve(specifier, context, next) {
    try {
        return await next(specifier, context);
    } catch (err) {
        const relative = specifier.startsWith(".") || specifier.startsWith("/");
        if (err.code === "ERR_MODULE_NOT_FOUND" && relative && !specifier.endsWith(".ts")) {
            return next(specifier + ".ts", context);
        }
        throw err;
    }
}
export async function load(url, context, next) {
    if (url.endsWith("/handler.ts")) {
        const loaded = await next(url, { ...context, format: "module-typescript" });
        return { ...loaded, format: "module-typescript" };
    }
    return next(url, context);
}
`;

let registered = false;

/** Import `<srcDir>/handler.ts` with the layer resolved from source. */
export async function importHandler(srcDir) {
    if (!registered) {
        register("data:text/javascript," + encodeURIComponent(HOOKS));
        registered = true;
    }
    return import(pathToFileURL(`${srcDir}/handler.ts`).href);
}
