/**
 * Self-hosted text-generation models in the catalog.
 *
 * A row per installed `text` Model on the `vllm-async` profile (vLLM on SageMaker async), under
 * the `internal` provider and keyed by its stable `providerModelId`. Text in, text out, so the
 * catalog derives `chat` for it. The endpoint is asynchronous, so the row declares
 * `invocationMode: 'async'`: `/invoke` refuses it inline and `?async=true` takes the
 * `text_generation` job path (`runtime-text.ts`). `maxInputTokens` and `maxOutputTokens` are
 * the package's engine window and answer bound.
 *
 */

import { Logger } from "@aws-lambda-powertools/logger";

import type { ProviderModel } from "../../domain/models.js";
import { VLLM_ASYNC_PROFILE } from "../../infra/profiles/vllm-async.js";
import type {
  HomeCatalogRow,
  RuntimeDescriptorClient,
} from "../../infra/runtime-descriptors.js";
import { runtimeDescriptors } from "../../infra/runtime-descriptors.js";
import {
  selfHostedEntryFromRuntime,
  type ImageCatalogEntry,
} from "./sync-internal-image.js";

const logger = new Logger({
  serviceName: "catalog-sync-internal-text-generate",
});

export interface TextGenerateCatalogEntry extends ImageCatalogEntry {
  maxModelLen: number;
  maxOutputTokens: number;
}

function positiveInt(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value > 0
    ? value
    : null;
}

/** The entry, or null when the row is not a vllm-async model with a reviewed chat contract. */
export function textGenerateEntryFromRuntime(
  row: HomeCatalogRow,
): TextGenerateCatalogEntry | null {
  const descriptor = row.model.descriptor;
  if (!descriptor || descriptor.catalog.source?.profile !== VLLM_ASYNC_PROFILE)
    return null;
  const entry = selfHostedEntryFromRuntime(row, "text");
  if (!entry) return null;
  const text = descriptor.catalog.text ?? {};
  const maxModelLen = positiveInt(text.max_model_len);
  const maxOutputTokens = positiveInt(text.max_output_tokens);
  if (
    maxModelLen === null ||
    maxOutputTokens === null ||
    maxOutputTokens >= maxModelLen
  ) {
    logger.warn(
      "Runtime text-generation model declares no usable chat contract; not published",
      { providerModelId: row.providerModelId },
    );
    return null;
  }
  return { ...entry, maxModelLen, maxOutputTokens };
}

export function textGenerateEntriesFromRuntime(
  rows: readonly HomeCatalogRow[],
): TextGenerateCatalogEntry[] {
  return rows
    .map(textGenerateEntryFromRuntime)
    .filter((e): e is TextGenerateCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeTextGenerateEntries(
  client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<TextGenerateCatalogEntry[]> {
  if (!client) return [];
  return textGenerateEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalTextGenerateModels(
  tenantId: string,
  entries: readonly TextGenerateCatalogEntry[],
): ProviderModel[] {
  if (entries.length === 0) return [];
  const now = new Date().toISOString();
  logger.info("Seeding internal text-generation catalog", {
    count: entries.length,
    modelIds: entries.map((e) => e.modelId),
  });
  return entries.map((entry) => ({
    providerId: "internal",
    tenantId,
    providerModelId: entry.modelId,
    modelName: entry.displayName ?? entry.modelId,
    providerName: entry.selfHosted.huggingface
      ? "Hugging Face (self-hosted)"
      : "Media Lake (Self-hosted)",
    region: "",
    inputModalities: ["text"],
    outputModalities: ["text"],
    responseStreamingSupported: false,
    inferenceTypesSupported: ["ON_DEMAND"],
    status: "active",
    lastSyncedAt: now,
    transport: "internal-sagemaker",
    metadata: {
      invocationMode: "async",
      maxInputTokens: entry.maxModelLen - entry.maxOutputTokens,
      maxOutputTokens: entry.maxOutputTokens,
    },
    selfHosted: entry.selfHosted,
  }));
}
