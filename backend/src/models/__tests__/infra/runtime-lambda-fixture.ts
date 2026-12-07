/**
 * `lambda-container` runtime models for tests.
 *
 * Built from the Python-generated fixture ({@link fixtureView}) by rewriting the parts a
 * `lambda-container` install differs in — the driver, the image key, the placement member
 * and the target descriptor the driver's `build_descriptor` writes — so the parser under
 * test still reads the real stored shape.
 */

import {
    RuntimeDescriptorClient,
    _setRuntimeDescriptors,
    catalogRow,
    type HomeCatalogRow,
    type RuntimeModelView,
    type RuntimeTableReader,
} from '../../infra/runtime-descriptors.js';
import { deploymentItem, fixtureView, modelItem } from './runtime-fixture.js';

type Item = Record<string, unknown>;

export interface LambdaModelOptions {
    capability?: string;
    displayName?: string;
    embedding?: Record<string, unknown> | null;
    maxInputSeconds?: number | null;
    speech?: Item | null;
    status?: string;
    memoryMb?: number;
    architecture?: 'arm64' | 'x86_64';
}

export function aliasArnFor(providerModelId: string): string {
    return `arn:aws:lambda:eu-west-1:123456789012:function:ml-dev-model-${providerModelId}-0123456789:live`;
}

/** One installed `lambda-container` Model's view. */
export function lambdaView(providerModelId: string, opts: LambdaModelOptions = {}): RuntimeModelView {
    const installationId = `01JLAMBDA${providerModelId.replace(/[^A-Za-z0-9]/g, '').slice(0, 17).toUpperCase()}`;
    return fixtureView((fx) => {
        const model = modelItem(fx);
        const dep = deploymentItem(fx);
        const descriptor = model.descriptor as Item;
        const catalog = descriptor.catalog as Item;
        const sourceKey = `package:${providerModelId}#default`;
        Object.assign(model, {
            installation_id: installationId,
            provider_model_id: providerModelId,
            canonical_model_id: providerModelId,
            display_slug: providerModelId,
            source_key: sourceKey,
        });
        Object.assign(descriptor, {
            installation_id: installationId,
            provider_model_id: providerModelId,
            model_id: providerModelId,
            source_key: sourceKey,
            capability: opts.capability ?? 'transcribe',
        });
        Object.assign(catalog, {
            display_name: opts.displayName ?? providerModelId,
            embedding: opts.embedding ?? null,
            limits: { max_input_duration_seconds: opts.maxInputSeconds === undefined ? 1200 : opts.maxInputSeconds },
            speech: opts.speech === undefined ? catalog.speech : opts.speech,
            billing: { basis: 'invocation_duration' },
        });
        const members = (model.placement as { members: Item[] }).members;
        members[0] = { ...members[0], driver: 'lambda-container', image_key: 'lambda-runtime-v1#arm64' };
        const functionName = `ml-dev-model-${providerModelId}-0123456789`;
        Object.assign(dep, {
            installation_id: installationId,
            driver_id: 'lambda-container',
            image_key: 'lambda-runtime-v1#arm64',
            status: opts.status ?? 'ready',
            endpoint_name: functionName,
            physical_names: { functionName, logGroupName: `${functionName}-logs` },
            target_descriptor: {
                billing: {
                    accountId: '123456789012',
                    architecture: opts.architecture ?? 'arm64',
                    basis: 'invocation_duration',
                    memoryMb: String(opts.memoryMb ?? 4096),
                    region: 'eu-west-1',
                },
                deployment_id: dep.deployment_id,
                driver_id: 'lambda-container',
                driver_version: '1.0.0',
                endpoint_name: null,
                function_alias_arn: aliasArnFor(providerModelId),
                gateway: null,
                image_key: { architecture: 'arm64', contract: 'lambda-runtime-v1' },
                invocation_timeout_seconds: 900,
                io: null,
                location_id: 'home',
                mode: 'sync',
                profile: 'package',
                version: '1.0.0',
            },
        });
        for (const item of fx.items.partition) {
            item.PK = `MODEL#${installationId}`;
            item.installation_id = installationId;
        }
    });
}

/**
 * Install a descriptor client that knows exactly these views (by provider model id), for
 * the module-level `runtimeDescriptors()` the transports and catalog syncs call. Returns a
 * restore function.
 */
export function installRuntimeModels(views: readonly RuntimeModelView[]): () => void {
    const byProvider = new Map(views.map((v) => [v.model.providerModelId, v]));
    const reader: RuntimeTableReader = {
        async getItem() {
            throw new Error('the stub client answers from views; no table read expected');
        },
        async query() {
            throw new Error('the stub client answers from views; no table read expected');
        },
    };
    const client = new RuntimeDescriptorClient(reader);
    Object.assign(client, {
        byProviderModelId: async (id: string) => byProvider.get(id) ?? null,
        listHomeCatalog: async (): Promise<HomeCatalogRow[]> => views.map((v) => catalogRow(v, 'home')),
    });
    _setRuntimeDescriptors(client);
    return () => _setRuntimeDescriptors(undefined);
}
