/**
 * Self-hosted text-embedding models in the catalog (tei-async): a row per installed
 * model with its reviewed width, declared async for every modality.
 */

import { describe, expect, it } from "vitest";

import { decideExecutionMode } from "../../domain/embed-routing.js";
import { catalogRow } from "../../infra/runtime-descriptors.js";
import {
  syncInternalTextEmbedModels,
  textEmbedEntryFromRuntime,
} from "../../workers/catalog-sync/sync-internal-text-embed.js";
import { fixtureView, modelItem } from "../infra/runtime-fixture.js";

const REPO = "BAAI/bge-small-en-v1.5";
const PMID = `huggingface/${REPO}#default`;
const REV = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a";

function teiRow(
  edit: (
    catalog: Record<string, unknown>,
    descriptor: Record<string, unknown>,
  ) => void = () => {},
) {
  const view = fixtureView((fx) => {
    const model = modelItem(fx);
    model.provider_model_id = PMID;
    model.source_key = `hf:${REPO}#default`;
    model.desired_version = REV;
    const descriptor = model.descriptor as Record<string, unknown>;
    descriptor.provider_model_id = PMID;
    descriptor.source_key = `hf:${REPO}#default`;
    descriptor.desired_version = REV;
    descriptor.capability = "embed";
    const catalog = descriptor.catalog as Record<string, unknown>;
    catalog.display_name = "bge-small-en-v1.5";
    catalog.speech = null;
    catalog.trust = "reviewed";
    catalog.trust_evidence = null;
    catalog.embedding = {
      input_name: "inputs",
      input_shape: [null],
      output_name: "embeddings",
      output_dim: 384,
    };
    catalog.source = {
      type: "huggingface",
      repo: REPO,
      revision: REV,
      variant: "default",
      profile: "tei-async",
      admin_import: false,
      gated: false,
    };
    edit(catalog, descriptor);
  });
  return catalogRow(view, "home");
}

describe("textEmbedEntryFromRuntime", () => {
  it("publishes a tei-async model with its reviewed width, async for every item", () => {
    const entry = textEmbedEntryFromRuntime(teiRow());
    expect(entry?.modelId).toBe(PMID);
    expect(entry?.vectorDim).toBe(384);
    const [row] = syncInternalTextEmbedModels("t-1", [entry!]);
    expect(row).toMatchObject({
      providerId: "internal",
      providerModelId: PMID,
      inputModalities: ["text"],
      outputModalities: ["embedding"],
      transport: "internal-sagemaker",
      metadata: { invocationMode: "async", embeddingDimension: 384 },
    });
    const resolved = {
      metadata: row!.metadata,
      capabilities: ["embed"],
      providerModelId: PMID,
    };
    const text = [
      { id: "a", modality: "text" as const, content: { text: "x" } },
    ];
    expect(decideExecutionMode(resolved as never, false, text)).toBe("async");
  });

  it("publishes nothing without a width, or for another profile", () => {
    expect(
      textEmbedEntryFromRuntime(teiRow((c) => (c.embedding = null))),
    ).toBeNull();
    expect(
      textEmbedEntryFromRuntime(
        teiRow(
          (c) =>
            ((c.source as Record<string, unknown>).profile = "diffusers-async"),
        ),
      ),
    ).toBeNull();
  });
});
