"""Location API routes."""

import asyncio
import re
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from loguru import logger

from homebox_companion import HomeboxGateway
from homebox_companion.core.exceptions import HomeboxAuthError, HomeboxCompanionError
from homebox_companion.homebox.totals import location_totals

from ..dependencies import get_gateway, get_mutation_gateway, require_entity
from ..schemas.locations import LocationCreate, LocationUpdate

router = APIRouter()

_DIGIT_RUN = re.compile(r"(\d+)")


def natural_sort_key(name: str) -> tuple[tuple[int, int | str], ...]:
    """Sort key that orders embedded numbers numerically (1, 2, 10 instead of 1, 10, 2).

    Homebox returns siblings in plain lexicographic order, which scrambles
    numbered containers. Each digit run is compared as an integer; text runs
    are compared case-insensitively. Numeric parts sort before text parts so
    mixed-type comparisons stay well-defined.
    """
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in _DIGIT_RUN.split(name))


def sort_tree_naturally(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a naturally sorted copy of tree nodes and their children.

    The input comes directly from the Homebox client, so sorting must not
    mutate its dictionaries or nested child lists.
    """
    sorted_nodes: list[dict[str, Any]] = []
    for node in sorted(nodes, key=lambda n: natural_sort_key(str(n.get("name") or ""))):
        sorted_node = dict(node)
        children = node.get("children")
        if isinstance(children, list):
            sorted_node["children"] = sort_tree_naturally(children)
        sorted_nodes.append(sorted_node)
    return sorted_nodes


@router.get("/locations")
async def get_locations(
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
    filter_children: bool | None = Query(None),
) -> list[dict[str, Any]]:
    """Fetch all available locations.

    Args:
        filter_children: If true, returns only top-level locations.
    """
    return await gateway.list_locations(filter_children=filter_children)


@router.get("/locations/tree")
async def get_locations_tree(
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
    include_item_totals: bool = False,
) -> list[dict[str, Any]]:
    """Fetch the full recursive location tree for hierarchical navigation and search.

    Uses the native Homebox tree endpoint which returns all nesting levels,
    ensuring deeply nested locations are visible in search results.
    Totals are opt-in because they also require reading the item inventory.
    """
    if include_item_totals:
        try:
            async with asyncio.timeout(30):
                return sort_tree_naturally(await location_totals(gateway))
        except HomeboxAuthError:
            raise
        except (
            HomeboxCompanionError,
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
            ArithmeticError,
        ) as exc:
            logger.warning("Location totals unavailable ({})", type(exc).__name__)
            raise HTTPException(503, "Recursive totals unavailable") from exc
    return sort_tree_naturally(await gateway.get_location_tree())


@router.get("/locations/{location_id}")
async def get_location(
    location_id: str,
    *,
    enrich: bool = True,
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
) -> dict[str, Any]:
    """Fetch a specific location by ID with its children enriched with their own children info."""
    if not enrich:
        location = await gateway.get_location(location_id)
        return {**location, "children": sort_tree_naturally(location.get("children") or [])}
    # Fetch location details and flat list (for itemCount) in parallel
    location, all_locations = await asyncio.gather(
        gateway.get_location(location_id),
        gateway.list_locations(),
    )
    itemcount_lookup = {loc["id"]: loc.get("itemCount", 0) for loc in all_locations}

    # Enrich the location itself with itemCount
    location["itemCount"] = itemcount_lookup.get(location_id, location.get("itemCount", 0))

    # Enrich children with their own children info (for nested navigation)
    children = location.get("children", [])
    if children:
        # Fetch all child details in parallel for better performance
        async def fetch_child_details(child: dict[str, Any]) -> dict[str, Any]:
            try:
                child_details = await gateway.get_location(child["id"])
                return {
                    "id": child_details.get("id"),
                    "name": child_details.get("name"),
                    "description": child_details.get("description", ""),
                    "itemCount": itemcount_lookup.get(child["id"], 0),
                    "children": child_details.get("children", []),
                }
            except Exception as e:
                # Graceful degradation: if we can't get details, include basic info
                child_id = child.get("id")
                logger.warning(f"Failed to get details for child location {child_id}: {type(e).__name__}")
                return {
                    "id": child.get("id"),
                    "name": child.get("name"),
                    "description": child.get("description", ""),
                    "itemCount": itemcount_lookup.get(child.get("id", ""), 0),
                    "children": [],
                }

        enriched_children = await asyncio.gather(*[fetch_child_details(child) for child in children])
        location["children"] = sort_tree_naturally(enriched_children)

    return location


@router.post("/locations")
async def create_location(
    data: LocationCreate,
    gateway: Annotated[HomeboxGateway, Depends(get_mutation_gateway)],
) -> dict[str, Any]:
    """Create a new location."""
    if data.parent_id:
        await require_entity(gateway, data.parent_id, location=True)
    return await gateway.create_location(
        name=data.name,
        description=data.description,
        parent_id=data.parent_id,
    )


@router.put("/locations/{location_id}")
async def update_location(
    location_id: str,
    data: LocationUpdate,
    gateway: Annotated[HomeboxGateway, Depends(get_mutation_gateway)],
) -> dict[str, Any]:
    """Update an existing location."""
    try:
        await require_entity(gateway, location_id, location=True)
        if data.parent_id:
            await require_entity(gateway, data.parent_id, location=True)
        return await gateway.update_location(
            location_id=location_id,
            name=data.name,
            description=data.description if "description" in data.model_fields_set else None,
            parent_id=data.parent_id,
            preserve_parent="parent_id" not in data.model_fields_set,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
