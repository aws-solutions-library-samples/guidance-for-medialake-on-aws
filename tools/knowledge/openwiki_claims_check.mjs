#!/usr/bin/env node
// OpenWiki Grounded-Claims recheck — deterministic, no model, no credentials.
//
// Starts `openwiki mcp --host kiro` over stdio, calls `openwiki_begin {mode: "update"}`, and
// reports every Claim whose cited evidence hash no longer matches the code. The run it opens is
// abandoned (openwiki/.run.json is removed) so the working tree is left exactly as found.
//
// This is the CI gate for the claims layer: authoring still needs an agent (Kiro locally, or the
// maintainers' post-merge update job), but *detecting* drift needs nothing but the
// repository.
//
// Usage:
//   node tools/knowledge/openwiki_claims_check.mjs            # exit 1 when any claim is stale
//   node tools/knowledge/openwiki_claims_check.mjs --warn     # report only, exit 0
//   node tools/knowledge/openwiki_claims_check.mjs --json     # machine-readable issue list
//
// Env: OPENWIKI_BIN (default "openwiki"; CI uses a pinned global install).

import { execFileSync, spawn } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const RUN_STATE = resolve(REPO, 'openwiki/.run.json');
const LAST_UPDATE = resolve(REPO, 'openwiki/.last-update.json');
const args = new Set(process.argv.slice(2));
const hadRunState = existsSync(RUN_STATE);
// openwiki_begin stamps .last-update.json even for a run that is never finished; a check must be
// read-only, so the original bytes are restored on exit.
const lastUpdateBefore = existsSync(LAST_UPDATE) ? readFileSync(LAST_UPDATE) : null;

function mcpSession() {
    const env = { ...process.env, OPENWIKI_TELEMETRY_DISABLED: '1', DO_NOT_TRACK: '1' };
    const child = spawn(process.env.OPENWIKI_BIN || 'openwiki', ['mcp', '--host', 'kiro'], {
        cwd: REPO,
        env,
        stdio: ['pipe', 'pipe', 'pipe'],
    });
    let buf = '';
    const waiters = new Map();
    let stderr = '';
    child.stderr.on('data', (d) => (stderr += d));
    child.stdout.on('data', (d) => {
        buf += d;
        let i;
        while ((i = buf.indexOf('\n')) >= 0) {
            const line = buf.slice(0, i).trim();
            buf = buf.slice(i + 1);
            if (!line.startsWith('{')) continue;
            let msg;
            try {
                msg = JSON.parse(line);
            } catch {
                continue;
            }
            if (msg.id != null && waiters.has(msg.id)) {
                waiters.get(msg.id)(msg);
                waiters.delete(msg.id);
            }
        }
    });
    let next = 1;
    const request = (method, params, timeoutMs = Number(process.env.OPENWIKI_CLAIMS_TIMEOUT_MS || 120_000)) =>
        new Promise((ok, fail) => {
            const id = next++;
            const t = setTimeout(() => fail(new Error(`timeout waiting for ${method}\n${stderr}`)), timeoutMs);
            waiters.set(id, (m) => {
                clearTimeout(t);
                ok(m);
            });
            child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
        });
    const notify = (method, params) =>
        child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method, params }) + '\n');
    child.on('error', (e) => {
        for (const w of waiters.values()) w({ error: { message: String(e) } });
    });
    return { request, notify, close: () => child.kill(), stderr: () => stderr };
}

// OpenWiki refuses an update run ("Cannot advance page coverage ... not durable") unless every
// factual page has a committed Claims file whose verified pageVersion matches the page's current
// Markdown. openwiki_begin does not report that, so check it here — otherwise a page whose claims
// are missing from git (e.g. swallowed by a broad .gitignore rule) passes every check locally and
// only fails in CI when the model tries to author.
const STRUCTURAL_PAGES = new Set(['index.md', 'INSTRUCTIONS.md']);
async function coverageIssues() {
    const out = [];
    const tracked = new Set(
        execFileSync('git', ['ls-files', '-z', '--', 'openwiki/.claims'], { cwd: REPO, encoding: 'utf8' })
            .split('\0')
            .filter(Boolean),
    );
    let store = null;
    try {
        const root = execFileSync('npm', ['root', '-g'], { encoding: 'utf8' }).trim();
        const mod = await import(pathToFileURL(resolve(root, 'openwiki/dist/claims/brains/code/store.js')).href);
        store = new mod.ClaimsStore(REPO);
    } catch {
        // Internal module path moved (OpenWiki upgrade): keep the git-tracking check, skip versions.
    }
    // The bundle is the wiki (2026-10-09): pages live at any depth. Only the pages that OWN
    // claims are checked for durability — a document with no sidecar is narrative that OpenWiki
    // has not claimed, which is allowed; a sidecar whose page is not committed is not.
    const pages = store ? await store.discoverPages() : [];
    for (const page of pages) {
        const claims = `openwiki/.claims/${page.slice('/openwiki/'.length).replace(/\.md$/, '.json')}`;
        if (!existsSync(resolve(REPO, claims))) continue;
        if (!tracked.has(claims)) {
            out.push({ kind: 'uncommitted', page, resources: [`${claims} is not tracked by git (check .gitignore)`] });
            continue;
        }
        if (!store) continue;
        try {
            const persisted = await store.loadPage(page);
            if (!persisted?.verification || persisted.pageVersion !== (await store.hashPage(page))) {
                out.push({ kind: 'unverified', page, resources: ['page Markdown changed outside OpenWiki; re-submit the page'] });
            }
        } catch (e) {
            out.push({ kind: 'unverified', page, resources: [String(e.message || e).slice(0, 160)] });
        }
    }
    return out;
}

function cleanup() {
    // Never leave a run we opened; never delete one that existed before we started.
    if (!hadRunState && existsSync(RUN_STATE)) rmSync(RUN_STATE);
    if (lastUpdateBefore !== null) writeFileSync(LAST_UPDATE, lastUpdateBefore);
    else if (existsSync(LAST_UPDATE)) rmSync(LAST_UPDATE);
}

async function main() {
    if (hadRunState) {
        console.error(
            'openwiki/.run.json exists — an OpenWiki run is in progress. Finish or remove it before checking.',
        );
        return 2;
    }
    const s = mcpSession();
    try {
        const init = await s.request('initialize', {
            protocolVersion: '2025-06-18',
            capabilities: {},
            clientInfo: { name: 'okf-claims-check', version: '1' },
        });
        if (init.error) throw new Error(init.error.message);
        s.notify('notifications/initialized', {});
        const r = await s.request('tools/call', {
            name: 'openwiki_begin',
            arguments: { root: REPO, mode: 'update' },
        });
        const text = (r.result?.content || []).map((c) => c.text || '').join('');
        if (r.error || r.result?.isError) throw new Error(`openwiki_begin failed: ${r.error?.message || text}`);
        const state = JSON.parse(text);
        const issues = [...(state.claimIssues || []), ...(await coverageIssues())];
        if (args.has('--json')) {
            console.log(JSON.stringify({ status: state.status, issues }, null, 1));
        } else if (state.status === 'noop' || issues.length === 0) {
            console.log('OpenWiki claims current: 0 stale.');
        } else {
            console.log(`OpenWiki claims STALE or not durable: ${issues.length}`);
            for (const i of issues) console.log(`  ${i.kind.padEnd(10)} ${i.page}  ${(i.resources || []).join(', ')}`);
            console.log(
                'Resolve by running an OpenWiki update ("update OpenWiki for this repository" in an agent with the OpenWiki integration).',
            );
        }
        // Stale claims honour --warn (re-authoring needs an agent); broken coverage never does —
        // it is a repository-state error that makes every future OpenWiki update run fail.
        const broken = issues.some((i) => i.kind === 'uncommitted' || i.kind === 'unverified');
        return broken || (issues.length && !args.has('--warn')) ? 1 : 0;
    } finally {
        s.close();
        cleanup();
    }
}

main()
    .then((code) => process.exit(code))
    .catch((e) => {
        cleanup();
        console.error(String(e?.stack || e));
        process.exit(2);
    });
