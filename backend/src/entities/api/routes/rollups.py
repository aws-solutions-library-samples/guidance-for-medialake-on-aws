"""Rollup read routes — where an identity appears, and who is in an asset.

Two views of one ledger, and both are reads of the aggregate rather than of the
appearance rows themselves:

* ``GET /entities/<entity_id>/rollups`` — the identity's own totals. One row per asset
  it appears in, plus the tenant-wide total.
* ``GET /entities/assets/<asset_id>/rollups`` — the reverse view: who is in this asset,
  ranked by screen time, with each person's name resolved.

**Why these are aggregates and not a query over the lane.** The ``appearances.people``
lane says *when* somebody is on screen; a client that wanted "how much" would have to
read every segment of every version of every asset and sum it. The contribution
ledger exists so that sum is written once, per run, and folded — which is also what
makes a re-run replace rather than double. Reading the fold is a single query; deriving
it on demand is a scan whose cost grows with the library.

**The lane is not a substitute for the reverse view, and vice versa.** The asset detail
timeline renders the lane directly (it is namespace-agnostic and discovers lanes on its
own), so this route deliberately does not duplicate it. What the lane cannot answer is
"who is in this asset" without the client reading and grouping every row — which is the
question a person opening an asset actually asks first.

"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from handler import app, tracer
from infra.identity_repository import IdentityRepository
from infra.repositories import EntityRepository

from models import (
    AssetPeopleListResponse,
    AssetPersonResponse,
    IdentityRollupListResponse,
    IdentityRollupResponse,
)
from shared_utilities import get_current_context, json_response
from shared_utilities.identity_features import ENV_FACES_ENABLED, feature_enabled

_identity = IdentityRepository()
_entities = EntityRepository()

#: Dimension names the ledger folds into (``rollup.logic``). Mirrored rather than
#: imported: the worker is a separate deployment unit and the API cannot import from
#: ``workers/``. A parity test keeps the two honest.
DIMENSION_ASSET = "asset"
DIMENSION_TENANT = "tenant"

#: Cap on people returned for one asset. A feature film with a large cast is the real
#: upper bound and it is nowhere near this; the cap exists so a pathological asset
#: cannot make one request unbounded.
MAX_PEOPLE_PER_ASSET = 500


@app.get("/entities/<entity_id>/rollups")
@tracer.capture_method
def get_entity_rollups(entity_id: str):
    """Every folded aggregate for one identity, tenant total first.

    404s when the entity does not exist for the caller's tenant, rather than returning
    an empty rollup set: "this person has no appearances" and "this person is not
    yours" are different answers, and conflating them would let a caller probe for ids.

    An identity that exists but has never appeared returns an empty ``assets`` list and
    a null ``tenant`` — a legitimate state for anyone created by hand rather than by a
    face run.

    Raises:
        NotFoundError: 404 when no entity with this id exists for the tenant.
    """
    ctx = get_current_context()

    if _entities.get(ctx.tenant_id, entity_id) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    rows = _identity.list_aggregates(ctx.tenant_id, entity_id)

    tenant_row = next(
        (row for row in rows if str(row.get("dimension_type")) == DIMENSION_TENANT), None
    )
    asset_rows = [row for row in rows if str(row.get("dimension_type")) == DIMENSION_ASSET]
    # Screen time descending: the ranking a "where does this person appear most" panel
    # exists to show. Ties fall back to the dimension id so the order is stable across
    # reads rather than following DynamoDB's.
    asset_rows.sort(
        key=lambda row: (-int(row.get("total_screen_time_ms") or 0), str(row.get("dimension_id"))),
    )

    return json_response(
        IdentityRollupListResponse(
            entity_id=entity_id,
            tenant=IdentityRollupResponse.from_item(tenant_row) if tenant_row else None,
            assets=[IdentityRollupResponse.from_item(row) for row in asset_rows],
        )
    )


@app.get("/entities/assets/<asset_id>/rollups")
@tracer.capture_method
def get_asset_people(asset_id: str):
    """Who appears in this asset, ranked by screen time, with names resolved.

    Registered as a four-segment route so it cannot collide with the three-segment
    ``/entities/assets/<asset_id>`` relationship read.

    Does NOT 404 on an asset with nobody in it. Unlike the identity read above there is
    nothing to probe for — the caller already holds the asset id, tenant scoping is on
    the partition key, and "no faces were found in this video" is the common, correct
    answer for most of a library. An empty list is that answer.
    """
    ctx = get_current_context()

    rows = _identity.list_asset_rollups(ctx.tenant_id, asset_id)[:MAX_PEOPLE_PER_ASSET]

    # One read per person to resolve the name. Bounded by the row count above, and the
    # alternative — storing the name on the rollup — would go stale on every rename,
    # which is exactly the denormalisation an identity model with a canonical id exists
    # to avoid.
    people: list[AssetPersonResponse] = []
    for row in rows:
        entity_id = str(row.get("entity_id") or "")
        entity = _entities.get(ctx.tenant_id, entity_id) if entity_id else None
        people.append(AssetPersonResponse.from_item(row, entity))

    return json_response(AssetPeopleListResponse(asset_id=asset_id, items=people))


def faces_enabled() -> bool:
    """Whether the deployment runs face analysis at all.

    Not used to gate either route: an appearance rollup is a historical record, and a
    deployment that turns face analysis off does not thereby un-see what it already
    recorded. Exposed so a caller that wants to hide an empty panel can ask.
    """
    return feature_enabled(ENV_FACES_ENABLED)
