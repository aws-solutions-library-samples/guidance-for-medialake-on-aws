"""Capability Registry — tracks per-service, per-capability, per-region availability.

Stores records in the Config Service DynamoDB table using single-table design:
    PK = TENANT#{tenantId}
    SK = CAPABILITY#{service}#{capability}#{region}

Supports:
- Built-in capability matrix seeding (AWS AI/ML, third-party APIs, data services)
- Nightly refresh of system capabilities
- Tenant-level overrides for capability availability
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from domain.satellite_models import RegionalCapability

logger = Logger(child=True)

TABLE_NAME_ENV = "CONFIG_TABLE"
SYSTEM_TENANT = "SYSTEM"


# ---------------------------------------------------------------------------
# Built-in capability matrix
# ---------------------------------------------------------------------------

# AWS AI/ML services — representative regional availability
_AWS_AI_ML_CAPABILITIES: list[dict[str, Any]] = [
    # Bedrock
    {
        "service": "bedrock",
        "capability": "invoke-model",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "ap-northeast-1"],
        "async_supported": True,
    },
    {
        "service": "bedrock",
        "capability": "invoke-model",
        "category": "ai-ml",
        "regions": ["eu-central-1", "ap-southeast-1"],
        "async_supported": True,
        "inference_profile": "cross-region",
    },
    # Textract
    {
        "service": "textract",
        "capability": "document-analysis",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "eu-central-1"],
        "async_supported": True,
    },
    # Rekognition
    {
        "service": "rekognition",
        "capability": "detect-labels",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "ap-northeast-1", "ap-southeast-1"],
        "async_supported": False,
    },
    # Comprehend
    {
        "service": "comprehend",
        "capability": "detect-sentiment",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1"],
        "async_supported": True,
    },
    # Transcribe
    {
        "service": "transcribe",
        "capability": "start-transcription",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "ap-northeast-1"],
        "async_supported": True,
    },
    # Translate
    {
        "service": "translate",
        "capability": "translate-text",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "eu-central-1"],
        "async_supported": False,
    },
    # Polly
    {
        "service": "polly",
        "capability": "synthesize-speech",
        "category": "ai-ml",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "ap-northeast-1"],
        "async_supported": True,
    },
    # MediaConvert
    {
        "service": "mediaconvert",
        "capability": "create-job",
        "category": "media",
        "regions": [
            "us-east-1",
            "us-west-2",
            "eu-west-1",
            "eu-central-1",
            "ap-northeast-1",
            "ap-southeast-1",
        ],
        "async_supported": True,
    },
]

# Third-party API services — globally available via their own endpoints
_THIRD_PARTY_CAPABILITIES: list[dict[str, Any]] = [
    {
        "service": "twelvelabs",
        "capability": "video-understanding",
        "category": "third-party",
        "source": "static",
        "regions": ["us-east-1", "us-west-2", "eu-west-1"],
        "endpoint": "https://api.twelvelabs.io",
        "async_supported": True,
    },
    {
        "service": "openai",
        "capability": "chat-completion",
        "category": "third-party",
        "source": "static",
        "regions": ["us-east-1", "us-west-2", "eu-west-1", "eu-central-1", "ap-northeast-1"],
        "endpoint": "https://api.openai.com",
        "async_supported": False,
    },
    {
        "service": "anthropic",
        "capability": "messages",
        "category": "third-party",
        "source": "static",
        "regions": ["us-east-1", "us-west-2", "eu-west-1"],
        "endpoint": "https://api.anthropic.com",
        "async_supported": False,
    },
    {
        "service": "runway",
        "capability": "video-generation",
        "category": "third-party",
        "source": "static",
        "regions": ["us-east-1", "us-west-2"],
        "endpoint": "https://api.dev.runwayml.com",
        "async_supported": True,
    },
]

# Data services — accessible only via primary API
_DATA_SERVICE_CAPABILITIES: list[dict[str, Any]] = [
    {
        "service": "opensearch",
        "capability": "search",
        "category": "data",
        "source": "static",
        "availability": "PRIMARY_ONLY",
    },
    {
        "service": "opensearch",
        "capability": "index",
        "category": "data",
        "source": "static",
        "availability": "PRIMARY_ONLY",
    },
    {
        "service": "neptune",
        "capability": "query",
        "category": "data",
        "source": "static",
        "availability": "PRIMARY_ONLY",
    },
    {
        "service": "neptune",
        "capability": "mutate",
        "category": "data",
        "source": "static",
        "availability": "PRIMARY_ONLY",
    },
]


def _expand_capability_matrix() -> list[dict[str, Any]]:
    """Expand the built-in matrix into flat per-region records."""
    records: list[dict[str, Any]] = []

    # AWS AI/ML + media services
    for entry in _AWS_AI_ML_CAPABILITIES:
        for region in entry["regions"]:
            records.append(
                {
                    "service": entry["service"],
                    "capability": entry["capability"],
                    "category": entry["category"],
                    "region": region,
                    "available": True,
                    "async_supported": entry.get("async_supported", False),
                    "inference_profile": entry.get("inference_profile"),
                    "source": "system",
                }
            )

    # Third-party APIs
    for entry in _THIRD_PARTY_CAPABILITIES:
        for region in entry["regions"]:
            records.append(
                {
                    "service": entry["service"],
                    "capability": entry["capability"],
                    "category": entry["category"],
                    "region": region,
                    "available": True,
                    "async_supported": entry.get("async_supported", False),
                    "endpoint": entry.get("endpoint"),
                    "source": "static",
                }
            )

    # Data services — single record with PRIMARY_ONLY marker
    primary_region = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
    for entry in _DATA_SERVICE_CAPABILITIES:
        records.append(
            {
                "service": entry["service"],
                "capability": entry["capability"],
                "category": entry["category"],
                "region": primary_region,
                "available": True,
                "async_supported": False,
                "source": "static",
                "availability": "PRIMARY_ONLY",
            }
        )

    return records


# ---------------------------------------------------------------------------
# Capability Registry
# ---------------------------------------------------------------------------


class CapabilityRegistry:
    """Registry for per-service, per-capability, per-region availability.

    Uses the Config Service DynamoDB table (single-table design).
    """

    def __init__(self, table_name: str | None = None) -> None:
        self._dynamodb = boto3.resource("dynamodb")
        resolved_name = table_name or os.environ.get(TABLE_NAME_ENV, "")
        self._table = self._dynamodb.Table(resolved_name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}"

    @staticmethod
    def _capability_sk(service: str, capability: str, region: str) -> str:
        return f"CAPABILITY#{service}#{capability}#{region}"

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def get_capability(
        self,
        tenant_id: str,
        service: str,
        capability: str,
        region: str,
    ) -> RegionalCapability | None:
        """Get a specific capability record, preferring tenant override over system default.

        Tenant overrides take precedence over system-level records.
        """
        # Check tenant override first
        tenant_item = self._get_item(tenant_id, service, capability, region)
        if tenant_item and tenant_item.get("source") == "tenant_override":
            return self._to_model(tenant_item)

        # Fall back to system default
        system_item = self._get_item(SYSTEM_TENANT, service, capability, region)
        if tenant_item:
            return self._to_model(tenant_item)
        if system_item:
            return self._to_model(system_item)
        return None

    def list_capabilities(
        self,
        tenant_id: str,
        service: str | None = None,
        region: str | None = None,
    ) -> list[RegionalCapability]:
        """List capabilities, merging system defaults with tenant overrides.

        Tenant overrides replace matching system records.
        """
        # Get system capabilities
        system_caps = self._query_capabilities(SYSTEM_TENANT, service, region)

        # Get tenant-specific overrides
        tenant_caps = (
            self._query_capabilities(tenant_id, service, region)
            if tenant_id != SYSTEM_TENANT
            else []
        )

        # Merge: tenant overrides replace system defaults
        merged: dict[str, RegionalCapability] = {}
        for cap in system_caps:
            key = f"{cap.service}#{cap.capability}#{cap.region}"
            merged[key] = cap
        for cap in tenant_caps:
            key = f"{cap.service}#{cap.capability}#{cap.region}"
            merged[key] = cap

        return list(merged.values())

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def set_tenant_override(
        self,
        tenant_id: str,
        service: str,
        capability: str,
        region: str,
        override: dict[str, Any],
    ) -> None:
        """Set a tenant-level override for a capability.

        Override dict may contain: available, async_supported, endpoint,
        inference_profile.
        """
        now = datetime.now(UTC).isoformat()
        item: dict[str, Any] = {
            "PK": self._pk(tenant_id),
            "SK": self._capability_sk(service, capability, region),
            "service": service,
            "capability": capability,
            "region": region,
            "source": "tenant_override",
            "updated_at": now,
            "Type": "Capability",
        }
        # Apply override fields
        for field in ("available", "async_supported", "endpoint", "inference_profile", "category"):
            if field in override:
                item[field] = override[field]

        # Preserve category from system record if not in override
        if "category" not in item:
            system_item = self._get_item(SYSTEM_TENANT, service, capability, region)
            if system_item:
                item["category"] = system_item.get("category", "ai-ml")
            else:
                item["category"] = "ai-ml"

        self._table.put_item(Item=item)
        logger.info(
            "Tenant override set",
            extra={
                "tenant_id": tenant_id,
                "service": service,
                "capability": capability,
                "region": region,
            },
        )

    def seed_system_capabilities(self) -> int:
        """Seed the built-in capability matrix into DynamoDB.

        Returns the number of records written.
        """
        records = _expand_capability_matrix()
        now = datetime.now(UTC).isoformat()
        count = 0

        with self._table.batch_writer() as batch:
            for record in records:
                item: dict[str, Any] = {
                    "PK": self._pk(SYSTEM_TENANT),
                    "SK": self._capability_sk(
                        record["service"], record["capability"], record["region"]
                    ),
                    "service": record["service"],
                    "capability": record["capability"],
                    "category": record["category"],
                    "region": record["region"],
                    "available": record.get("available", True),
                    "async_supported": record.get("async_supported", False),
                    "source": record.get("source", "system"),
                    "Type": "Capability",
                    "created_at": now,
                    "updated_at": now,
                }
                # Optional fields
                if record.get("endpoint"):
                    item["endpoint"] = record["endpoint"]
                if record.get("inference_profile"):
                    item["inference_profile"] = record["inference_profile"]
                if record.get("availability"):
                    item["availability"] = record["availability"]

                batch.put_item(Item=item)
                count += 1

        logger.info("System capabilities seeded", extra={"count": count})
        return count

    def refresh_capabilities(self) -> int:
        """Nightly refresh — re-seeds system capabilities.

        Only updates system-level records (source != 'tenant_override').
        Tenant overrides are preserved.
        Returns the number of records refreshed.
        """
        return self.seed_system_capabilities()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_item(
        self,
        tenant_id: str,
        service: str,
        capability: str,
        region: str,
    ) -> dict[str, Any] | None:
        """Get a single capability item from DynamoDB."""
        response = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._capability_sk(service, capability, region),
            }
        )
        return response.get("Item")

    def _query_capabilities(
        self,
        tenant_id: str,
        service: str | None = None,
        region: str | None = None,
    ) -> list[RegionalCapability]:
        """Query capability records for a tenant with optional service/region filters."""
        pk = self._pk(tenant_id)
        sk_prefix = "CAPABILITY#"
        if service:
            sk_prefix = f"CAPABILITY#{service}#"

        response = self._table.query(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
        )
        items = response.get("Items", [])

        # Handle pagination
        while "LastEvaluatedKey" in response:
            response = self._table.query(
                KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))

        # Filter by region if specified
        if region:
            items = [item for item in items if item.get("region") == region]

        return [self._to_model(item) for item in items]

    @staticmethod
    def _to_model(item: dict[str, Any]) -> RegionalCapability:
        """Convert a DynamoDB item to a RegionalCapability model."""
        return RegionalCapability(
            service=item["service"],
            capability=item["capability"],
            category=item.get("category", "ai-ml"),
            region=item["region"],
            available=item.get("available", True),
            async_supported=item.get("async_supported", False),
            endpoint=item.get("endpoint"),
            inference_profile=item.get("inference_profile"),
            source=item.get("source", "system"),
        )
