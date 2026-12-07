"""Bedrock model standards and the inference-profile table the CDK resolves IDs from.

Most Claude models have no in-Region ID: they are called through a geographic
(``us.``, ``eu.``, ``jp.`` ...) or the ``global.`` cross-Region inference profile,
and which of those exist depends on the model as well as the source Region. CDK has
to fix a few IDs at synth (the interface agent's ``BEDROCK_MODEL_ID``, the seeded
Agent Fabric model profiles, IAM ARNs), so this table records, per model, which
profile serves which deployable source Region and where it routes. The Models
service does not read it: it discovers profiles at runtime (``ListInferenceProfiles``).

Sources (accessed 2026-12-01):
https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-5.html,
https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5.html,
https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html,
https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-opus-5-5.html,
https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-twelvelabs-marengo-embed-3-0.html
and https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-support.html.
Only source Regions in ``Regions.DEPLOYABLE`` are encoded.

Pure Python: ``constants`` must import on a bare interpreter
(``tests/test_constants_import_is_dependency_free.py``).
"""

from __future__ import annotations

from typing import ClassVar

_US_CORE = ("us-east-1", "us-east-2", "us-west-2")
#: ``us.`` from a US or Canada source routes to the three core US Regions, plus the
#: source itself when it is us-west-1 or ca-central-1.
_CLAUDE_US: dict[str, tuple[str, ...]] = {
    "us-east-1": _US_CORE,
    "us-east-2": _US_CORE,
    "us-west-1": (*_US_CORE, "us-west-1"),
    "us-west-2": _US_CORE,
    "ca-central-1": (*_US_CORE, "ca-central-1"),
}

_EU_CORE = ("eu-central-1", "eu-north-1", "eu-south-1", "eu-south-2", "eu-west-1", "eu-west-3")
#: ``eu.`` routes to the six core EU Regions, plus London when London is the source.
_CLAUDE_EU: dict[str, tuple[str, ...]] = {
    "eu-west-1": _EU_CORE,
    "eu-west-2": (*_EU_CORE, "eu-west-2"),
    "eu-west-3": _EU_CORE,
    "eu-central-1": _EU_CORE,
    "eu-north-1": _EU_CORE,
}
_CLAUDE_CA: dict[str, tuple[str, ...]] = {"ca-central-1": ("ca-central-1", "ca-west-1")}
_CLAUDE_AU: dict[str, tuple[str, ...]] = {"ap-southeast-2": ("ap-southeast-2", "ap-southeast-4")}
_CLAUDE_JP: dict[str, tuple[str, ...]] = {
    "ap-northeast-1": ("ap-northeast-1", "ap-northeast-3"),
    "ap-northeast-3": ("ap-northeast-1", "ap-northeast-3"),
}
_CLAUDE_IN: dict[str, tuple[str, ...]] = {"ap-south-1": ("ap-south-1", "ap-south-2")}

#: Profile prefixes that name a geography rather than a Region.
_PROFILE_PREFIXES = ("us", "ca", "eu", "apac", "jp", "au", "in", "global", "us-gov")


class BedrockModels:
    """The standard Bedrock models and where each can be invoked from."""

    STANDARD_SONNET = "anthropic.claude-sonnet-5-5"
    SONNET_5 = "anthropic.claude-sonnet-5"
    STANDARD_HAIKU = "anthropic.claude-haiku-5-5"
    STANDARD_OPUS = "anthropic.claude-opus-5-5"
    MARENGO_EMBED_3 = "twelvelabs.marengo-embed-3-0-v1:0"

    #: The deploy-config ``default_claude_model`` names → the bare model ID.
    #: ``haiku`` is the latest Haiku. Sonnet 4.6 is deliberately not offered.
    CLAUDE_MODELS: ClassVar[dict[str, str]] = {
        "sonnet-5.5": STANDARD_SONNET,
        "sonnet-5": SONNET_5,
        "opus-5.5": STANDARD_OPUS,
        "haiku": STANDARD_HAIKU,
    }
    DEFAULT_CLAUDE_MODEL = "sonnet-5.5"

    #: Values ``bedrock_geography`` accepts.
    GEOGRAPHIES: tuple[str, ...] = ("us", "ca", "eu", "apac", "jp", "au", "in", "global")

    #: model → profile prefix → source Region → destination Regions. ``global`` has
    #: no source list: it is offered from every Region the model's card lists, and
    #: routes worldwide.
    PROFILES: ClassVar[dict[str, dict[str, dict[str, tuple[str, ...]]]]] = {
        # Sonnet 5.5: us, ca, eu, au and global. No jp and no apac profile.
        STANDARD_SONNET: {"us": _CLAUDE_US, "ca": _CLAUDE_CA, "eu": _CLAUDE_EU, "au": _CLAUDE_AU},
        # Sonnet 5: us, eu, au, in and global. No ca, jp or apac profile.
        SONNET_5: {"us": _CLAUDE_US, "eu": _CLAUDE_EU, "au": _CLAUDE_AU, "in": _CLAUDE_IN},
        STANDARD_HAIKU: {
            "us": _CLAUDE_US,
            "ca": _CLAUDE_CA,
            "eu": _CLAUDE_EU,
            "au": _CLAUDE_AU,
            "jp": _CLAUDE_JP,
        },
        # Opus 5.5 has no ca profile.
        STANDARD_OPUS: {"us": _CLAUDE_US, "eu": _CLAUDE_EU, "au": _CLAUDE_AU, "jp": _CLAUDE_JP},
        # Marengo: one source Region per geography, and no global profile.
        MARENGO_EMBED_3: {"us": {"us-east-1": _US_CORE}, "eu": {"eu-west-1": _EU_CORE}},
    }

    #: Models offered as a ``global.`` profile.
    GLOBAL: ClassVar[frozenset[str]] = frozenset(
        {STANDARD_SONNET, SONNET_5, STANDARD_HAIKU, STANDARD_OPUS}
    )

    #: Regions where the bare model ID can be invoked in-Region. Only cards whose
    #: programmatic-access table gives an in-Region endpoint are encoded: the Sonnet 5
    #: card's availability grid marks some Regions In-Region while its programmatic
    #: table says N/A, so it is left to a profile.
    IN_REGION: ClassVar[dict[str, tuple[str, ...]]] = {
        STANDARD_OPUS: ("eu-west-2",),
        MARENGO_EMBED_3: ("us-east-1", "eu-west-1", "ap-northeast-2"),
    }

    @classmethod
    def claude_model_id(cls, name: str) -> str:
        """The bare model ID for a ``default_claude_model`` name."""
        try:
            return cls.CLAUDE_MODELS[name]
        except KeyError:
            raise ValueError(
                f"unknown default_claude_model {name!r}; choose one of {sorted(cls.CLAUDE_MODELS)}"
            ) from None

    @classmethod
    def geo_preference(cls, region: str) -> list[str]:
        """Geographic prefixes for ``region``, most local first.

        The order of ``geoProfilePreference`` in
        ``backend/src/models/domain/inference-profile.ts``; keep the two in step. The
        Indian Regions prefer ``in`` (Sonnet 5 offers an ``in.`` profile there).
        """
        r = region.lower()
        if r.startswith("us-"):
            return ["us"]
        if r.startswith("ca-"):
            return ["ca", "us"]
        if r.startswith("eu-"):
            return ["eu"]
        if r in ("ap-northeast-1", "ap-northeast-3"):
            return ["jp", "apac"]
        if r in ("ap-southeast-2", "ap-southeast-4"):
            return ["au", "apac"]
        if r in ("ap-south-1", "ap-south-2"):
            return ["in", "apac"]
        if r.startswith("ap-"):
            return ["apac"]
        return []

    @classmethod
    def inference_id(cls, model_id: str, region: str, geography: str | None = None) -> str:
        """The ID to invoke ``model_id`` with from ``region``.

        A prefixed ID or an ARN is a deliberate pin and is returned unchanged, and so
        is a bare ID this table does not know (the operator chose it). Otherwise the
        in-Region ID if one is offered, else the most local geographic profile. An
        explicit ``geography`` overrides the derived one; ``global`` is never chosen
        without it, because that moves data out of the deployment's geography.

        Raises ValueError when no profile of the model serves the Region.
        """
        if model_id.startswith("arn:") or model_id.split(".", 1)[0] in _PROFILE_PREFIXES:
            return model_id
        profiles = cls.PROFILES.get(model_id)
        if profiles is None and model_id not in cls.GLOBAL:
            return model_id
        profiles = profiles or {}

        if geography is None:
            if region in cls.IN_REGION.get(model_id, ()):
                return model_id
            for prefix in cls.geo_preference(region):
                if region in profiles.get(prefix, {}):
                    return f"{prefix}.{model_id}"
        elif geography == "global":
            if model_id in cls.GLOBAL:
                return f"global.{model_id}"
        elif region in profiles.get(geography, {}):
            return f"{geography}.{model_id}"

        chosen = f"the '{geography}' geography" if geography else "its geography"
        raise ValueError(
            f"Bedrock model '{model_id}' has no inference profile for {chosen} in {region}. "
            "Set 'bedrock_geography: global' in the deploy config to route it worldwide, "
            "or choose a model the Region serves (default_claude_model, which also sets "
            "the seeded agents' default, or interface_agent_model_id)."
        )

    @classmethod
    def destination_regions(cls, model_id: str, prefix: str, source_region: str) -> tuple[str, ...]:
        """Regions a ``prefix.`` profile of ``model_id`` routes to from ``source_region``."""
        return cls.PROFILES.get(model_id, {}).get(prefix, {}).get(source_region, ())
