"""Assemble flat single-table rows into the nested four-axis tree."""

from aws_lambda_powertools import Logger

logger = Logger()


def assemble_tree(rows: list[dict]) -> dict:
    core = next((r for r in rows if r.get("entity_type") == "asset_core"), None)
    if core is None:
        raise ValueError("asset tree is missing the core metadata (asset_core) row")

    reps: dict[str, dict] = {}
    comps: dict[tuple[str, str], dict] = {}
    relationships: list[dict] = []

    # First pass: representations
    for r in rows:
        if r.get("entity_type") == "representation":
            reps[r["representation_id"]] = {**r, "components": []}
    # Second pass: components
    for r in rows:
        if r.get("entity_type") == "component":
            comp = {**r, "locations": []}
            comps[(r["representation_id"], r["component_id"])] = comp
            rep = reps.get(r["representation_id"])
            if rep is not None:
                rep["components"].append(comp)
    # Third pass: locations + relationships
    for r in rows:
        et = r.get("entity_type")
        if et == "location":
            comp = comps.get((r["representation_id"], r["component_id"]))
            if comp is not None:
                comp["locations"].append(r)
            else:
                logger.warning(
                    "assemble_tree: orphan location dropped (component missing)",
                    extra={
                        "location_id": r.get("location_id"),
                        "representation_id": r.get("representation_id"),
                        "component_id": r.get("component_id"),
                    },
                )
        elif et == "relationship":
            relationships.append(r)

    return {**core, "representations": list(reps.values()), "relationships": relationships}
