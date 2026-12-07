"""Principal builder for standardizing identity from authentication strategies."""

from aws_lambda_powertools import Logger

from models import AuthStrategy, Principal, PrincipalType

logger = Logger(child=True)


class PrincipalBuilder:
    """Build standardized principal object from authentication strategy results."""

    @staticmethod
    def build(
        principal_type: PrincipalType,
        principal_id: str,
        tenant_id: str,
        auth_strategy: AuthStrategy,
        email: str | None = None,
        permissions: list[str] | None = None,
        metadata: dict | None = None,
    ) -> Principal:
        """Build a standardized principal object.

        Args:
            principal_type: Type of principal (user, service, api_key)
            principal_id: Unique identifier for the principal
            tenant_id: Tenant identifier
            auth_strategy: Authentication strategy used
            email: Email address (for users)
            permissions: List of permissions granted
            metadata: Additional metadata

        Returns:
            Standardized Principal object
        """
        logger.debug(
            "Building principal",
            extra={
                "principal_type": principal_type.value,
                "principal_id": principal_id,
                "tenant_id": tenant_id,
                "auth_strategy": auth_strategy.value,
            },
        )

        return Principal(
            principalType=principal_type,
            principalId=principal_id,
            tenantId=tenant_id,
            email=email,
            permissions=permissions or [],
            authStrategy=auth_strategy,
            metadata=metadata or {},
        )

    @staticmethod
    def to_avp_entity(principal: Principal) -> dict:
        """Convert principal to AVP entity format.

        Args:
            principal: Principal object

        Returns:
            AVP entity dict
        """
        entity_type = f"MediaLake::{principal.principal_type.value.capitalize()}"

        attributes = {
            "tenant_id": {"string": principal.tenant_id},
            "principal_id": {"string": principal.principal_id},
            "auth_strategy": {"string": principal.auth_strategy.value},
        }

        if principal.email:
            attributes["email"] = {"string": principal.email}

        if principal.permissions:
            attributes["permissions"] = {
                "set": [{"string": perm} for perm in principal.permissions]
            }

        # Add metadata as attributes
        for key, value in principal.metadata.items():
            if isinstance(value, str):
                attributes[f"meta_{key}"] = {"string": value}
            elif isinstance(value, int | float):
                attributes[f"meta_{key}"] = {"long": int(value)}
            elif isinstance(value, bool):
                attributes[f"meta_{key}"] = {"boolean": value}

        return {
            "entityType": entity_type,
            "entityId": principal.principal_id,
            "attributes": attributes,
        }
