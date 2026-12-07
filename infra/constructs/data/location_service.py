"""Amazon Location Service basemap for the entity-view map card.

Provisions a Location **Map** resource (a vector basemap style). Its name is a
deterministic constant (``{prefix}-{env}-basemap``) that the entity service
stack sets directly in the API Lambda's environment (``LOCATION_MAP_NAME``) —
nothing is published to SSM and nothing reaches the browser, because no consumer
needs a deployment-varying fact. (An earlier design published the name to SSM
for the UI exports Lambda to emit into ``aws-exports.json``; the block it fed is
retired — the frontend probes the fixed same-origin proxy instead.)

## Auth model: the entities API proxy, not an API key and not browser SigV4

ALS API keys are blocked in this account (``geo:CreateKey`` is denied by an SCP
guardrail against long-lived credentials), and the browser holds no AWS
credentials at all. Map style/tiles/sprites/glyphs are served by the entities
API's same-origin ``/v1/entities/maps/*`` proxy (``routes/maps_proxy.py``):
MapLibre sends its ordinary Cognito Bearer token, and the API Lambda calls ALS
with its own role — granted ``geo:GetMap*`` on this one map ARN in
``EntityServiceStack`` (read-only, resource-restricted).

"""

from aws_cdk import aws_location as location

from constructs._cdk import Construct


class LocationServiceMap(Construct):
    """A Location Service basemap, served through the entities API map proxy."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        resource_prefix: str,
        environment: str,
    ) -> None:
        super().__init__(scope, construct_id)

        self.map_name = f"{resource_prefix}-{environment}-basemap"

        # A vector basemap. Esri "Navigation" is a clean, label-rich street style
        # that reads well in both light and dark UI; MapLibre can restyle it
        # client-side later if a darker basemap is wanted.
        self.map = location.CfnMap(
            self,
            "EntityBasemap",
            map_name=self.map_name,
            configuration=location.CfnMap.MapConfigurationProperty(
                style="VectorEsriNavigation",
            ),
            description="Media Lake entity-view basemap (location map card).",
        )
