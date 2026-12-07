"""Reading the generation origin back off a landed object's tags.

The Models Service stamps ``medialake-model-*`` object tags when it saves a
generated artifact into a connector-watched bucket. The connector then registers
the asset, and the core captures those tags as the asset's ``source_tags`` — so
the provenance is already recorded and already searchable.

What was missing is the *graph*. ``produced_by`` on the landed representation is
``{"kind": "connector_run"}``, which is true and unhelpful: the connector did
register the object, but nothing in the run-graph then names the model that made
it, so the lineage read answered "a connector ingested this" for media a model
generated.

This module turns the tags into the producer record the lineage projector needs.
It reads rather than re-derives: the models service already decided what the
provenance is, and a second source of truth would be one that disagrees.

Pure functions only — no AWS imports.

"""

from __future__ import annotations

#: The generation tag vocabulary, mirroring ``uploads/registration.py`` exactly.
#:
#: Divergence here is silent: a renamed key does not fail, it produces assets
#: whose lineage cannot be read.
TAG_MODEL_JOB = "medialake-model-job"
TAG_MODEL_PROVIDER = "medialake-model-provider"
TAG_MODEL_ID = "medialake-model-id"
TAG_SOURCE_ASSET = "medialake-source-asset"
TAG_DERIVATION = "medialake-derivation"


def generated_by_from_object_tags(
    object_tags: dict[str, str] | None,
) -> dict[str, object] | None:
    """The model invocation that produced this object, or None.

    Keyed on the job id alone. It is the one tag always present when a model
    produced the object — it outlives the artifact, carries the cost row, and is
    what the lineage vertex is keyed on — so a payload without it is not a
    generation regardless of what else it carries.

    Provider and model id are included when present but never invented: an empty
    string here would read as a model with no name rather than an unknown one, and
    S3 rejects blank tag values anyway, so absent means absent.
    """
    if not object_tags:
        return None

    job_id = object_tags.get(TAG_MODEL_JOB)
    if not job_id:
        return None

    generated_by: dict[str, object] = {"kind": "model_invocation", "jobId": job_id}
    for tag, key in (
        (TAG_MODEL_PROVIDER, "provider"),
        (TAG_MODEL_ID, "modelId"),
        # The transformation, when there was one. ``source_asset`` and
        # ``derivation`` travel together — they answer "what was this made from"
        # and "is it a new work or a version of that one" — so a reader that has
        # one can rely on having the other.
        (TAG_DERIVATION, "derivation"),
    ):
        value = object_tags.get(tag)
        if value:
            generated_by[key] = value

    # Several sources are legitimate for a derivative — a composite of two images,
    # or a prompt built by describing three — so this is a list even when it holds
    # one. ``sourceAssetId`` stays alongside it, naming the primary source, because
    # it is what the single-target derivations claim against and what every reader
    # written before multiple sources existed still asks for.
    source_asset_ids = decode_source_asset_tag(object_tags.get(TAG_SOURCE_ASSET))
    if source_asset_ids:
        generated_by["sourceAssetIds"] = source_asset_ids
        generated_by["sourceAssetId"] = source_asset_ids[0]
    return generated_by


#: Delimiter between several source asset ids in one object tag.
#:
#: A space, because an S3 tag value admits only letters, numbers, spaces and
#: ``+ - = . _ : / @``. The ``|`` framing the graph layer uses for multivalue
#: properties is not legal in a tag, and a copy carrying it would be rejected.
SOURCE_ASSET_TAG_DELIMITER = " "


def decode_source_asset_tag(value: str | None) -> list[str]:
    """The source asset ids in a ``medialake-source-asset`` tag, in tag order.

    A single id decodes to a one-element list, so an object tagged before several
    sources were expressible reads back unchanged. De-duplicated because the same
    asset named twice is one source, and a repeat would project a second identical
    edge.
    """
    if not value:
        return []
    seen: dict[str, None] = {}
    for member in value.split(SOURCE_ASSET_TAG_DELIMITER):
        member = member.strip()
        if member:
            seen.setdefault(member, None)
    return list(seen)


def contribution_from_object_tags(object_tags: dict[str, str] | None) -> dict[str, object] | None:
    """The provenance-contract contribution for a model-generated object, or None.

    Identities from the tags (job id as the invocation, ``provider/modelId`` as the
    model coordinate). The tags carry no display names, so ``nameAtWrite`` is empty
    rather than guessed; the lineage projector joins the invocation id to the
    Models service's own snapshot.
    """
    legacy = generated_by_from_object_tags(object_tags)
    if not legacy:
        return None
    model_id = str(legacy.get("modelId") or "")
    provider = str(legacy.get("provider") or "")
    if not model_id:
        return None
    return {
        "role": str(legacy.get("derivation") or "generation"),
        "invocationId": str(legacy["jobId"]),
        "model": {
            "kind": "model",
            "id": model_id,
            "coordinate": f"{provider}/{model_id}" if provider else model_id,
            "nameAtWrite": "",
        },
        "assurance": "asserted",
        "hops": 0,
    }


def derived_from_object_tags(object_tags: dict[str, str] | None) -> list[dict[str, object]]:
    """``derivedFrom`` artefact refs for the source assets the tags name."""
    legacy = generated_by_from_object_tags(object_tags)
    if not legacy:
        return []
    return [{"kind": "asset", "id": str(a)} for a in legacy.get("sourceAssetIds") or []]
